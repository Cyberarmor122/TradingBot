"""Bounded in-memory cache for OHLCV candles."""

import logging
from collections import deque

from tradingbot.market_data.models import Candle

logger = logging.getLogger(__name__)

MAX_CANDLES = 500  # ~8 hours at 1m resolution


class MarketDataCache:
    """Thread-safe bounded candle cache keyed by (symbol, timeframe)."""

    def __init__(self, max_candles: int = MAX_CANDLES):
        self._max = max_candles
        self._data: dict[tuple[str, str], deque[Candle]] = {}

    def _key(self, symbol: str, timeframe: str) -> tuple[str, str]:
        return (symbol, timeframe)

    def append(self, candle: Candle) -> None:
        key = self._key(candle.symbol, candle.timeframe)
        if key not in self._data:
            self._data[key] = deque(maxlen=self._max)
        buf = self._data[key]
        # Replace last candle if same timestamp (update in-progress candle)
        if buf and buf[-1].timestamp == candle.timestamp:
            buf[-1] = candle
        else:
            buf.append(candle)

    def get(self, symbol: str, timeframe: str) -> list[Candle]:
        """Return candles oldest-first."""
        return list(self._data.get(self._key(symbol, timeframe), []))

    def length(self, symbol: str, timeframe: str) -> int:
        return len(self._data.get(self._key(symbol, timeframe), []))

    def seed(self, symbol: str, timeframe: str, candles: list[Candle]) -> None:
        """Pre-populate cache from historical data on startup."""
        key = self._key(symbol, timeframe)
        self._data[key] = deque(candles[-self._max:], maxlen=self._max)
        logger.info(
            "Seeded cache %s/%s with %d candles", symbol, timeframe, len(self._data[key])
        )
