"""
ChiefAnalyst — synthesizes a written market thesis from recent classified news.

The thesis is the bot's running world-view. It feeds:
  - The Decision Gate (veto layer)
  - The Telegram /thesis command + daily briefing
  - The "BREAKING news" alerts (re-runs on NEWS_CRITICAL)

We deliberately use a higher-tier Claude model here (default Sonnet) because
this single call drives all trading decisions for the next refresh interval —
it's the right place to spend tokens, not on scoring individual headlines.

The synthesis is grounded in actual articles, never invented. The prompt
forces JSON output with explicit schema; on parse failure we fall back to
the previous thesis instead of trading on garbage.
"""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import Optional

import anthropic

from tradingbot.analyst.models import (
    REGIME_MIXED,
    REGIME_RISK_OFF,
    REGIME_RISK_ON,
    STANCE_DOVISH,
    STANCE_HAWKISH,
    STANCE_NEUTRAL,
    MarketThesis,
)
from tradingbot.core.event_bus import EventBus, THESIS_UPDATED
from tradingbot.storage.repositories import NewsRepository, ThesisRepository
from tradingbot.utils.time_utils import utcnow

logger = logging.getLogger(__name__)


SYSTEM_PROMPT = """\
You are a senior macro-and-crypto analyst at a quantitative trading desk.
Your job is to synthesise a single, disciplined world-view from the news
items provided. The trading bot relies entirely on your thesis to decide
which positions to open or avoid for the next few hours.

Rules:
- Ground every statement in the articles you are shown. Do NOT invent events.
- If the evidence is thin or contradictory, lower the conviction.
- Be willing to say "risk_off" or "mixed" — there is no bias toward action.
- Geopolitical heat: 0 = calm, 5 = elevated, 8 = serious shock, 10 = systemic.
- BTC/ETH bias is the directional tilt for the NEXT 2-4 HOURS, not long-term.

You MUST return ONE valid JSON object with exactly these keys and no extra
text, no markdown, no code fences:

{
  "regime": "risk_on" | "risk_off" | "mixed",
  "macro_stance": "hawkish" | "neutral" | "dovish",
  "geopolitical_heat": <float 0..10>,
  "btc_bias": <float -1..+1>,
  "eth_bias": <float -1..+1>,
  "conviction": <float 0..1>,
  "narrative": "<3-5 sentence written commentary citing the catalysts>",
  "key_catalysts": ["<short bullet>", "..."],
  "key_risks":     ["<short bullet>", "..."]
}
"""


USER_PROMPT_TEMPLATE = """\
Synthesise a market thesis from the following {n} classified news items.
For each item we show the importance tag and the dominant category.

Articles (most important first):
{articles}

{sentiment_block}

Return the JSON object now.
"""


# Bounds enforced on every numeric output, both for safety and to keep the
# thesis stable if the model misbehaves.
def _clip(value, lo, hi, default):
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    if v != v:  # NaN
        return default
    return max(lo, min(hi, v))


class ChiefAnalyst:
    def __init__(
        self,
        api_key: str,
        news_repo: NewsRepository,
        thesis_repo: ThesisRepository,
        event_bus: EventBus,
        *,
        model: str = "claude-sonnet-4-6",
        thesis_validity_minutes: int = 60,
        lookback_hours: float = 6.0,
        max_articles_in_prompt: int = 35,
        max_output_tokens: int = 1500,
    ):
        self._client = anthropic.AsyncAnthropic(api_key=api_key) if api_key else None
        self._news = news_repo
        self._theses = thesis_repo
        self._bus = event_bus
        self._model = model
        self._validity = timedelta(minutes=thesis_validity_minutes)
        self._lookback_hours = lookback_hours
        self._max_articles = max_articles_in_prompt
        self._max_tokens = max_output_tokens
        self._current: Optional[MarketThesis] = None

    # ---- Public API -------------------------------------------------------

    @property
    def current(self) -> Optional[MarketThesis]:
        """The in-memory thesis (also persisted in DB). May be None at boot."""
        return self._current

    async def hydrate_from_db(self) -> None:
        """Load the most recent thesis from the DB on startup."""
        row = await self._theses.get_active()
        if row is None:
            row = await self._theses.get_latest()
        if row is None:
            return
        try:
            self._current = MarketThesis(
                id=row["id"],
                created_at=_parse_iso(row["created_at"]),
                valid_until=_parse_iso(row["valid_until"]),
                regime=row["regime"],
                macro_stance=row["macro_stance"],
                geopolitical_heat=float(row["geopolitical_heat"]),
                btc_bias=float(row["btc_bias"]),
                eth_bias=float(row["eth_bias"]),
                conviction=float(row["conviction"]),
                narrative=row["narrative"],
                key_catalysts=json.loads(row["key_catalysts"] or "[]"),
                key_risks=json.loads(row["key_risks"] or "[]"),
                model=row["model"] or "",
                input_news_count=row["input_news_count"] or 0,
                trigger=row["trigger"] or "scheduled",
            )
            logger.info("Loaded existing thesis #%d (regime=%s)", row["id"], row["regime"])
        except Exception as e:
            logger.error("Failed to hydrate thesis from DB: %s", e)

    async def refresh(self, trigger: str = "scheduled") -> Optional[MarketThesis]:
        """Synthesise a new thesis from recent news. Returns None on hard failure."""
        if self._client is None:
            logger.warning("ChiefAnalyst: no API key, skipping refresh")
            return None

        rows = await self._news.get_recent_classified(
            hours=self._lookback_hours,
            min_importance="normal",
            limit=self._max_articles,
        )
        if not rows:
            logger.info("ChiefAnalyst: no classified news in last %.1fh — skipping",
                        self._lookback_hours)
            return None

        prompt = self._build_prompt(rows)

        try:
            response = await self._client.messages.create(
                model=self._model,
                max_tokens=self._max_tokens,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as e:
            logger.error("ChiefAnalyst Claude call failed: %s", e)
            return None

        raw = response.content[0].text if response.content else ""
        parsed = self._parse_response(raw)
        if parsed is None:
            logger.error("ChiefAnalyst: could not parse Claude response (first 300): %s",
                         raw[:300])
            return None

        now = utcnow()
        thesis = MarketThesis(
            created_at=now,
            valid_until=now + self._validity,
            regime=parsed["regime"],
            macro_stance=parsed["macro_stance"],
            geopolitical_heat=parsed["geopolitical_heat"],
            btc_bias=parsed["btc_bias"],
            eth_bias=parsed["eth_bias"],
            conviction=parsed["conviction"],
            narrative=parsed["narrative"],
            key_catalysts=parsed["key_catalysts"],
            key_risks=parsed["key_risks"],
            model=self._model,
            input_news_count=len(rows),
            trigger=trigger,
        )

        try:
            thesis.id = await self._theses.insert(thesis.to_db_dict())
        except Exception as e:
            logger.error("Failed to persist thesis: %s", e)

        self._current = thesis
        logger.info(
            "ChiefAnalyst: new thesis #%s (%s, %s, geo=%.1f, btc=%+.2f, eth=%+.2f, "
            "conviction=%.2f, trigger=%s)",
            thesis.id, thesis.regime, thesis.macro_stance, thesis.geopolitical_heat,
            thesis.btc_bias, thesis.eth_bias, thesis.conviction, trigger,
        )

        try:
            await self._bus.publish(THESIS_UPDATED, thesis)
        except Exception as e:
            logger.error("Failed to publish THESIS_UPDATED: %s", e)

        return thesis

    # ---- Internals --------------------------------------------------------

    def _build_prompt(self, rows) -> str:
        articles_lines = []
        sentiment_lines = []
        for i, row in enumerate(rows, start=1):
            importance = row["importance"] or "normal"
            category = row["category"] or "other"
            topics = row["topics"] or ""
            title = (row["title"] or "").replace("\n", " ")[:200]
            summary = (row["summary"] or "").replace("\n", " ")[:250]
            articles_lines.append(
                f"[{i}] ({importance.upper()}, {category}, topics: {topics or '-'})"
                f"\n     Title:   {title}"
                f"\n     Summary: {summary}"
            )
            if row["sentiment_score"] is not None:
                sentiment_lines.append(
                    f"[{i}] sentiment={float(row['sentiment_score']):+.2f} "
                    f"conf={float(row['sentiment_confidence'] or 0):.2f}"
                )

        sentiment_block = ""
        if sentiment_lines:
            sentiment_block = (
                "Per-article sentiment scores from prior pass "
                "(use as supporting evidence, not as the answer):\n"
                + "\n".join(sentiment_lines)
            )

        return USER_PROMPT_TEMPLATE.format(
            n=len(rows),
            articles="\n\n".join(articles_lines),
            sentiment_block=sentiment_block,
        )

    def _parse_response(self, text: str) -> Optional[dict]:
        text = text.strip()
        if text.startswith("```"):
            # Strip code fences just in case
            text = text.strip("`")
            if text.startswith("json"):
                text = text[4:].strip()

        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            # Try to find the first balanced object
            start = text.find("{")
            end = text.rfind("}")
            if start == -1 or end == -1 or end <= start:
                return None
            try:
                data = json.loads(text[start : end + 1])
            except json.JSONDecodeError:
                return None

        regime = str(data.get("regime", REGIME_MIXED)).lower()
        if regime not in (REGIME_RISK_ON, REGIME_RISK_OFF, REGIME_MIXED):
            regime = REGIME_MIXED

        stance = str(data.get("macro_stance", STANCE_NEUTRAL)).lower()
        if stance not in (STANCE_HAWKISH, STANCE_NEUTRAL, STANCE_DOVISH):
            stance = STANCE_NEUTRAL

        catalysts = data.get("key_catalysts") or []
        if not isinstance(catalysts, list):
            catalysts = [str(catalysts)]
        risks = data.get("key_risks") or []
        if not isinstance(risks, list):
            risks = [str(risks)]

        narrative = str(data.get("narrative") or "").strip()
        if not narrative:
            return None  # No commentary -> useless thesis

        return {
            "regime": regime,
            "macro_stance": stance,
            "geopolitical_heat": _clip(data.get("geopolitical_heat"), 0.0, 10.0, 5.0),
            "btc_bias": _clip(data.get("btc_bias"), -1.0, 1.0, 0.0),
            "eth_bias": _clip(data.get("eth_bias"), -1.0, 1.0, 0.0),
            "conviction": _clip(data.get("conviction"), 0.0, 1.0, 0.4),
            "narrative": narrative[:2000],
            "key_catalysts": [str(c)[:200] for c in catalysts][:8],
            "key_risks":     [str(r)[:200] for r in risks][:8],
        }


def _parse_iso(s: str):
    from tradingbot.utils.time_utils import from_iso
    return from_iso(s)
