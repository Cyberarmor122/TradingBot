"""Market data fetcher — polls OHLCV from the exchange and updates the cache."""

import logging
from datetime import datetime, timezone

from tradingbot.core.event_bus import EventBus, CANDLE_UPDATED
from tradingbot.exchange.base import BaseExchangeClient
from tradingbot.market_data.cache import MarketDataCache
from tradingbot.market_data.models import Candle
from tradingbot.storage.repositories import OHLCVRepository

logger = logging.getLogger(__name__)


class MarketDataFetcher:
    """Fetches OHLCV data and maintains the in-memory cache."""

    def __init__(
        self,
        exchange: BaseExchangeClient,
        cache: MarketDataCache,
        event_bus: EventBus,
        ohlcv_repo: OHLCVRepository,
        symbols: list[str],
        timeframe: str,
    ):
        self._exchange = exchange
        self._cache = cache
        self._bus = event_bus
        self._repo = ohlcv_repo
        self._symbols = symbols
        self._timeframe = timeframe

    async def seed_from_db(self) -> None:
        """On startup: load historical candles from SQLite into the cache."""
        for symbol in self._symbols:
            rows = await self._repo.get_recent(symbol, self._timeframe, limit=500)
            candles = [
                Candle(
                    symbol=symbol,
                    timeframe=self._timeframe,
                    timestamp=datetime.fromisoformat(row["timestamp"]).replace(tzinfo=timezone.utc),
                    open=row["open"],
                    high=row["high"],
                    low=row["low"],
                    close=row["close"],
                    volume=row["volume"],
                )
                for row in rows
            ]
            if candles:
                self._cache.seed(symbol, self._timeframe, candles)
                logger.info("Seeded %s with %d candles from DB", symbol, len(candles))
            else:
                logger.info("No historical data in DB for %s — will fetch from exchange", symbol)
                await self._fetch_and_seed(symbol)

    async def _fetch_and_seed(self, symbol: str) -> None:
        """Initial fetch from exchange when DB has no data."""
        try:
            candles = await self._exchange.fetch_ohlcv(symbol, self._timeframe, limit=500)
            self._cache.seed(symbol, self._timeframe, candles)
            await self._repo.bulk_insert([c.to_dict() for c in candles])
        except Exception as e:
            logger.error("Failed to seed %s from exchange: %s", symbol, e)

    async def fetch_latest(self) -> None:
        """Fetch the last 2 candles for each symbol and update the cache."""
        for symbol in self._symbols:
            try:
                candles = await self._exchange.fetch_ohlcv(
                    symbol, self._timeframe, limit=2
                )
                if not candles:
                    continue
                for candle in candles:
                    self._cache.append(candle)

                # Persist to DB (bulk_insert with IGNORE on duplicate)
                await self._repo.bulk_insert([c.to_dict() for c in candles])

                # Notify strategy to evaluate
                latest = candles[-1]
                await self._bus.publish(
                    CANDLE_UPDATED,
                    {"symbol": symbol, "timeframe": self._timeframe, "candle": latest},
                )
                logger.debug("Fetched candle %s close=%.4f", symbol, latest.close)
            except Exception as e:
                logger.error("Failed to fetch OHLCV for %s: %s", symbol, e)
