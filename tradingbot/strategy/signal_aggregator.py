"""
Signal aggregator — combines technical + sentiment signals into a trade decision.

Output: aggregate score in [-1, +1]
  >= buy_threshold  → BUY signal
  <= sell_threshold → SELL signal
  otherwise         → HOLD
"""

import logging
from dataclasses import dataclass
from typing import Optional

from tradingbot.indicators.calculator import TechnicalSignalBundle
from tradingbot.storage.repositories import NewsRepository

logger = logging.getLogger(__name__)


@dataclass
class TradeSignal:
    symbol: str
    action: str          # "buy", "sell", "hold"
    aggregate_score: float
    technical_score: float
    sentiment_score: float
    sentiment_age_hours: Optional[float]
    signal_data: dict    # Full breakdown for DB storage


class SignalAggregator:
    """Aggregates technical and sentiment signals into a trading decision."""

    def __init__(
        self,
        news_repo: NewsRepository,
        technical_weight: float = 0.65,
        sentiment_weight: float = 0.35,
        buy_threshold: float = 0.60,
        sell_threshold: float = -0.60,
        sentiment_max_age_hours: float = 2.0,
        min_sentiment_confidence: float = 0.5,
    ):
        self._repo = news_repo
        self._tech_weight = technical_weight
        self._sent_weight = sentiment_weight
        self._buy_threshold = buy_threshold
        self._sell_threshold = sell_threshold
        self._max_age = sentiment_max_age_hours
        self._min_confidence = min_sentiment_confidence

    async def evaluate(
        self,
        symbol: str,
        technical: TechnicalSignalBundle,
    ) -> TradeSignal:
        """Compute aggregate signal for a symbol."""
        tech_score = technical.composite

        # Fetch recent sentiment from DB
        scored_rows = await self._repo.get_recent_scored(hours=self._max_age)

        # Filter for this symbol or general market news
        base_asset = symbol.split("/")[0]  # e.g. "BTC" from "BTC/USDT"
        relevant = []
        for row in scored_rows:
            syms = row["relevant_symbols"] or "[]"
            try:
                import json
                sym_list = json.loads(syms)
            except Exception:
                sym_list = []
            if not sym_list or base_asset in sym_list:
                relevant.append(row)

        sentiment_score = 0.0
        sentiment_age_hours = None
        tech_w = self._tech_weight
        sent_w = self._sent_weight

        if relevant:
            # Weighted average by confidence
            total_weight = sum(r["sentiment_confidence"] or 0.5 for r in relevant)
            if total_weight > 0:
                sentiment_score = sum(
                    (r["sentiment_score"] or 0.0) * (r["sentiment_confidence"] or 0.5)
                    for r in relevant
                ) / total_weight

            # Calculate age of most recent relevant article
            from tradingbot.utils.time_utils import from_iso, seconds_ago
            most_recent = max(relevant, key=lambda r: r["fetched_at"])
            sentiment_age_hours = seconds_ago(from_iso(most_recent["fetched_at"])) / 3600
        else:
            # No recent sentiment — rely entirely on technicals
            logger.debug("[%s] No recent sentiment — using 100%% technical weight", symbol)
            tech_w = 1.0
            sent_w = 0.0

        aggregate = tech_score * tech_w + sentiment_score * sent_w

        if aggregate >= self._buy_threshold:
            action = "buy"
        elif aggregate <= self._sell_threshold:
            action = "sell"
        else:
            action = "hold"

        signal = TradeSignal(
            symbol=symbol,
            action=action,
            aggregate_score=aggregate,
            technical_score=tech_score,
            sentiment_score=sentiment_score,
            sentiment_age_hours=sentiment_age_hours,
            signal_data={
                "rsi": technical.rsi_signal,
                "macd": technical.macd_signal,
                "bb": technical.bb_signal,
                "ema": technical.ema_signal,
                "tech_composite": tech_score,
                "sentiment": sentiment_score,
                "tech_weight": tech_w,
                "sent_weight": sent_w,
                "aggregate": aggregate,
                "action": action,
            },
        )
        logger.info(
            "[%s] Signal: %s (agg=%.3f tech=%.3f sent=%.3f)",
            symbol, action.upper(), aggregate, tech_score, sentiment_score,
        )
        return signal
