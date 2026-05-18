"""
NewsClassifier — fast deterministic tagging of every fetched article.

Runs BEFORE Claude sentiment scoring so we can:
  1. Route high-importance items to the more expensive Sonnet model.
  2. Trigger an immediate thesis refresh + re-evaluation on CRITICAL items.
  3. Give the Chief Analyst structured topic counts (war, fed, etf, hack, ...)
     instead of forcing it to re-parse raw headlines.

Pure keyword/heuristic — zero API cost, zero non-determinism, easy to audit.
The matchers are intentionally conservative: we'd rather under-call CRITICAL
than spam the Telegram channel with false breaking-news alerts.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass

from tradingbot.news.base import (
    CATEGORY_CRYPTO,
    CATEGORY_GEOPOLITICS,
    CATEGORY_MACRO,
    CATEGORY_OTHER,
    CATEGORY_REGULATION,
    IMPORTANCE_CRITICAL,
    IMPORTANCE_HIGH,
    IMPORTANCE_LOW,
    IMPORTANCE_NORMAL,
    NewsItem,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Topic taxonomy
# ---------------------------------------------------------------------------
# Each topic has:
#   - a set of keyword regexes (case-insensitive, word-boundary aware)
#   - a base importance weight (added on hit)
#   - the category it maps to
#
# A single article can match multiple topics; the highest importance wins.
# ---------------------------------------------------------------------------

TOPIC_FED = "fed"
TOPIC_RATE_DECISION = "rate_decision"
TOPIC_CPI = "cpi"
TOPIC_JOBS = "jobs"
TOPIC_GDP = "gdp"
TOPIC_WAR = "war"
TOPIC_SANCTIONS = "sanctions"
TOPIC_ELECTION = "election"
TOPIC_GEOPOL_TENSION = "geopol_tension"
TOPIC_ETF = "etf"
TOPIC_HACK = "hack"
TOPIC_EXCHANGE_FAILURE = "exchange_failure"
TOPIC_REGULATION = "regulation"
TOPIC_SEC = "sec"
TOPIC_WHALE = "whale"
TOPIC_BTC = "btc"
TOPIC_ETH = "eth"
TOPIC_STABLECOIN = "stablecoin"
TOPIC_OTHER_CRYPTO = "other_crypto"


@dataclass(frozen=True)
class _TopicRule:
    name: str
    patterns: tuple[re.Pattern, ...]
    weight: float          # Heuristic weight added when ANY pattern matches.
    category: str
    critical: bool = False  # If True, a single hit promotes to CRITICAL.


def _compile(*kws: str) -> tuple[re.Pattern, ...]:
    return tuple(re.compile(rf"\b{kw}\b", re.IGNORECASE) for kw in kws)


# Order matters only for tie-breaking; importance is max() across hits.
_RULES: tuple[_TopicRule, ...] = (
    # ---- Critical macro catalysts ----
    _TopicRule(
        TOPIC_RATE_DECISION,
        _compile(
            r"rate hike", r"rate cut", r"rate decision", r"interest rate", r"fomc",
            r"basis points?", r"bps", r"hawkish", r"dovish",
        ),
        weight=0.8, category=CATEGORY_MACRO, critical=True,
    ),
    _TopicRule(
        TOPIC_FED,
        _compile(
            r"federal reserve", r"jerome powell", r"powell", r"the fed",
            r"ecb", r"european central bank", r"lagarde",
            r"bank of japan", r"boj", r"bank of england", r"boe",
        ),
        weight=0.55, category=CATEGORY_MACRO,
    ),
    _TopicRule(
        TOPIC_CPI,
        _compile(r"cpi", r"inflation", r"ppi", r"pce"),
        weight=0.55, category=CATEGORY_MACRO,
    ),
    _TopicRule(
        TOPIC_JOBS,
        _compile(r"nonfarm", r"jobs report", r"unemployment", r"payrolls"),
        weight=0.45, category=CATEGORY_MACRO,
    ),
    _TopicRule(
        TOPIC_GDP,
        _compile(r"gdp", r"recession", r"economic growth"),
        weight=0.4, category=CATEGORY_MACRO,
    ),
    # ---- Geopolitics ----
    _TopicRule(
        TOPIC_WAR,
        _compile(
            r"war", r"invasion", r"missile", r"airstrike", r"military strike",
            r"ceasefire", r"escalation", r"nuclear",
        ),
        weight=0.75, category=CATEGORY_GEOPOLITICS, critical=True,
    ),
    _TopicRule(
        TOPIC_SANCTIONS,
        _compile(r"sanctions?", r"embargo", r"tariff", r"trade war"),
        weight=0.6, category=CATEGORY_GEOPOLITICS,
    ),
    _TopicRule(
        TOPIC_ELECTION,
        _compile(r"election", r"president-elect", r"presidential", r"vote count"),
        weight=0.45, category=CATEGORY_GEOPOLITICS,
    ),
    _TopicRule(
        TOPIC_GEOPOL_TENSION,
        _compile(
            r"china taiwan", r"north korea", r"middle east", r"israel",
            r"iran", r"russia ukraine", r"ukraine",
        ),
        weight=0.4, category=CATEGORY_GEOPOLITICS,
    ),
    # ---- Crypto-specific catalysts ----
    _TopicRule(
        TOPIC_ETF,
        _compile(
            r"spot etf", r"bitcoin etf", r"ethereum etf", r"etf approval",
            r"etf flows?", r"etf inflows?", r"etf outflows?",
        ),
        weight=0.7, category=CATEGORY_CRYPTO, critical=True,
    ),
    _TopicRule(
        TOPIC_HACK,
        _compile(r"hack(ed|ing)?", r"exploit", r"drained", r"stolen", r"breach"),
        weight=0.75, category=CATEGORY_CRYPTO, critical=True,
    ),
    _TopicRule(
        TOPIC_EXCHANGE_FAILURE,
        _compile(
            r"exchange (collapse|bankruptcy|insolvent|halts?)",
            r"withdrawals? (paused|halted|frozen)", r"depeg(ged)?",
            r"liquidation cascade", r"insolvency",
        ),
        weight=0.85, category=CATEGORY_CRYPTO, critical=True,
    ),
    _TopicRule(
        TOPIC_REGULATION,
        _compile(
            r"regulation", r"crackdown", r"ban (on )?crypto", r"crypto ban",
            r"mica", r"licens(e|ing) regime",
        ),
        weight=0.55, category=CATEGORY_REGULATION,
    ),
    _TopicRule(
        TOPIC_SEC,
        _compile(r"\bsec\b", r"gary gensler", r"cftc", r"finra", r"doj charges?"),
        weight=0.55, category=CATEGORY_REGULATION,
    ),
    _TopicRule(
        TOPIC_WHALE,
        _compile(r"whale", r"large transfer", r"on-chain alert"),
        weight=0.2, category=CATEGORY_CRYPTO,
    ),
    _TopicRule(
        TOPIC_BTC,
        _compile(r"bitcoin", r"\bbtc\b"),
        weight=0.15, category=CATEGORY_CRYPTO,
    ),
    _TopicRule(
        TOPIC_ETH,
        _compile(r"ethereum", r"\beth\b", r"vitalik"),
        weight=0.15, category=CATEGORY_CRYPTO,
    ),
    _TopicRule(
        TOPIC_STABLECOIN,
        _compile(r"stablecoin", r"\busdt\b", r"\busdc\b", r"tether", r"circle"),
        weight=0.3, category=CATEGORY_CRYPTO,
    ),
    _TopicRule(
        TOPIC_OTHER_CRYPTO,
        _compile(
            r"solana", r"\bsol\b", r"\bxrp\b", r"ripple", r"\bbnb\b",
            r"binance", r"coinbase", r"kraken", r"crypto", r"defi", r"nft",
        ),
        weight=0.15, category=CATEGORY_CRYPTO,
    ),
)


# Importance thresholds applied to the SUM of all matched weights.
_THRESHOLD_HIGH = 0.65
_THRESHOLD_NORMAL = 0.25


class NewsClassifier:
    """Deterministic keyword classifier — runs in-process, no I/O."""

    def classify(self, item: NewsItem) -> NewsItem:
        """Mutate `item` in place with importance, category, topics, score."""
        haystack = f"{item.title}  {item.summary or ''}"

        matched_topics: list[str] = []
        category_scores: dict[str, float] = {}
        total_weight = 0.0
        promoted_critical = False

        for rule in _RULES:
            if any(p.search(haystack) for p in rule.patterns):
                matched_topics.append(rule.name)
                category_scores[rule.category] = (
                    category_scores.get(rule.category, 0.0) + rule.weight
                )
                total_weight += rule.weight
                if rule.critical:
                    promoted_critical = True

        if not matched_topics:
            item.importance = IMPORTANCE_LOW
            item.category = CATEGORY_OTHER
            item.topics = []
            item.classifier_score = 0.0
            item.is_important = False
            return item

        # Choose the dominant category (excluding the low-weight BTC/ETH/other
        # filler topics if a meatier category is present).
        category = max(category_scores.items(), key=lambda kv: kv[1])[0]

        if promoted_critical:
            importance = IMPORTANCE_CRITICAL
        elif total_weight >= _THRESHOLD_HIGH:
            importance = IMPORTANCE_HIGH
        elif total_weight >= _THRESHOLD_NORMAL:
            importance = IMPORTANCE_NORMAL
        else:
            importance = IMPORTANCE_LOW

        item.importance = importance
        item.category = category
        item.topics = matched_topics
        item.classifier_score = round(total_weight, 3)
        item.is_important = importance in (IMPORTANCE_HIGH, IMPORTANCE_CRITICAL)

        return item

    def classify_many(self, items: list[NewsItem]) -> list[NewsItem]:
        for it in items:
            self.classify(it)
        return items
