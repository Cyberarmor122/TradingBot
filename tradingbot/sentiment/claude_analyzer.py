"""
Sentiment analysis using Claude API.

Articles are batched over a configurable window to minimise API calls.
Already-scored articles are skipped via SQLite cache lookup.
Falls back to neutral (0.0) when the daily token budget is exceeded.
"""

import json
import logging
from typing import Optional

import anthropic

from tradingbot.core.state import BotState
from tradingbot.sentiment.models import SentimentScore
from tradingbot.storage.repositories import NewsRepository

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """\
You are a financial sentiment analyzer specialized in cryptocurrency markets.
Your job is to assess how a news article is likely to impact crypto asset prices
in the short term (next 1-24 hours).

Score each article and return ONLY a valid JSON array. No prose, no markdown,
no explanation outside the JSON structure.
"""

USER_PROMPT_TEMPLATE = """\
Score the following {n} news articles for their likely impact on cryptocurrency prices.

For each article return a JSON object with these exact keys:
- "id": the article id (integer, as provided)
- "score": float from -1.0 (very bearish) to +1.0 (very bullish), 0.0 = neutral
- "confidence": float from 0.0 (uncertain) to 1.0 (very certain)
- "symbols": JSON array of affected tickers (e.g. ["BTC", "ETH"]), empty array if general market
- "reasoning": one concise sentence explaining your score

Return a JSON array containing exactly {n} objects, one per article.

Articles:
{articles}
"""


class ClaudeAnalyzer:
    """Scores news items using Claude API."""

    def __init__(
        self,
        api_key: str,
        news_repo: NewsRepository,
        state: BotState,
        routine_model: str = "claude-haiku-4-5-20251001",
        important_model: str = "claude-sonnet-4-6",
        daily_token_budget: int = 150_000,
    ):
        self._client = anthropic.AsyncAnthropic(api_key=api_key)
        self._repo = news_repo
        self._state = state
        self._routine_model = routine_model
        self._important_model = important_model
        self._daily_token_budget = daily_token_budget

    async def score_pending(self) -> list[SentimentScore]:
        """Fetch all unscored news from DB and score them in one API call."""
        if not self._api_key_set():
            return []

        if self._state.claude_tokens_used_today >= self._daily_token_budget:
            logger.warning("Claude daily token budget exceeded — using neutral scores")
            return []

        raw_rows = await self._repo.get_unscored(limit=20)
        if not raw_rows:
            return []

        # Convert sqlite3.Row objects to plain dicts so .get() works
        rows = [dict(r) for r in raw_rows]

        # Separate important from routine articles (based on is_important flag)
        important = [r for r in rows if r.get("is_important")]
        routine = [r for r in rows if not r.get("is_important")]

        results: list[SentimentScore] = []
        if important:
            results.extend(await self._score_batch(important, self._important_model))
        if routine:
            results.extend(await self._score_batch(routine, self._routine_model))
        return results

    async def _score_batch(self, rows, model: str) -> list[SentimentScore]:
        """Score a batch of news items in a single API call."""
        articles_text = "\n".join(
            f"[{i+1}] Title: {row['title']}\n"
            f"     Summary: {(row['summary'] or '')[:300]}"
            for i, row in enumerate(rows)
        )
        prompt = USER_PROMPT_TEMPLATE.format(n=len(rows), articles=articles_text)

        try:
            response = await self._client.messages.create(
                model=model,
                max_tokens=4096,
                system=SYSTEM_PROMPT,
                messages=[{"role": "user", "content": prompt}],
            )
        except Exception as e:
            logger.error("Claude API call failed: %s", e)
            return []

        # Track token usage
        usage = getattr(response, "usage", None)
        if usage:
            tokens_used = getattr(usage, "input_tokens", 0) + getattr(usage, "output_tokens", 0)
            self._state.claude_tokens_used_today += tokens_used
            logger.debug("Claude tokens used this call: %d (daily total: %d)", tokens_used, self._state.claude_tokens_used_today)

        raw_text = response.content[0].text if response.content else ""
        scored = self._parse_response(raw_text, rows)

        # Persist to DB
        for score in scored:
            await self._repo.update_sentiment(
                url=score.url,
                score=score.score,
                confidence=score.confidence,
                reasoning=score.reasoning,
                relevant_symbols=score.relevant_symbols,
            )

        logger.info("Scored %d/%d articles with %s", len(scored), len(rows), model)
        return scored

    def _parse_response(self, text: str, rows) -> list[SentimentScore]:
        """Parse Claude's JSON response into SentimentScore objects."""
        try:
            # Strip markdown code fences if present
            if "```" in text:
                text = text.split("```")[1]
                if text.startswith("json"):
                    text = text[4:]
            text = text.strip()

            # If response was truncated, try to salvage complete objects
            if not text.endswith("]"):
                # Find last complete JSON object
                last_brace = text.rfind("},")
                if last_brace != -1:
                    text = text[:last_brace + 1] + "]"
                    logger.warning("Claude response truncated — salvaging partial JSON")
                else:
                    logger.error("Claude response unparseable: %s", text[:200])
                    return []

            data = json.loads(text)
        except json.JSONDecodeError:
            logger.error("Failed to parse Claude response as JSON: %s", text[:200])
            return []

        scores = []
        for item in data:
            try:
                idx = int(item.get("id", 0)) - 1
                if idx < 0 or idx >= len(rows):
                    continue
                row = rows[idx]
                scores.append(
                    SentimentScore(
                        url=row["url"],
                        score=float(max(-1.0, min(1.0, item.get("score", 0.0)))),
                        confidence=float(max(0.0, min(1.0, item.get("confidence", 0.5)))),
                        reasoning=str(item.get("reasoning", "")),
                        relevant_symbols=item.get("symbols", []),
                    )
                )
            except (KeyError, IndexError, TypeError, ValueError) as e:
                logger.warning("Could not parse sentiment item %s: %s", item, e)
        return scores

    def _api_key_set(self) -> bool:
        try:
            return bool(self._client.api_key)
        except Exception:
            return False
