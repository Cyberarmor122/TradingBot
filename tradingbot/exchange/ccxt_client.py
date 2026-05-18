"""
Live Binance exchange client using ccxt async_support.

All amounts are normalised to exchange precision before placement.
Rate limiting is handled by ccxt's built-in token bucket.
"""

import logging
from datetime import datetime, timezone

import ccxt.async_support as ccxt

from tradingbot.exchange.base import BaseExchangeClient
from tradingbot.market_data.models import Candle, Ticker
from tradingbot.utils.retry import exchange_retry

logger = logging.getLogger(__name__)


class BinanceClient(BaseExchangeClient):
    """Async Binance client wrapping ccxt."""

    def __init__(self, api_key: str = "", secret: str = ""):
        self._exchange = ccxt.binance({
            "apiKey": api_key,
            "secret": secret,
            "enableRateLimit": True,
            "options": {
                "defaultType": "spot",
                "recvWindow": 10000,
            },
        })

    @exchange_retry(max_attempts=5)
    async def fetch_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 500
    ) -> list[Candle]:
        raw = await self._exchange.fetch_ohlcv(symbol, timeframe, limit=limit)
        candles = []
        for row in raw:
            ts = datetime.fromtimestamp(row[0] / 1000, tz=timezone.utc)
            candles.append(Candle(
                symbol=symbol,
                timeframe=timeframe,
                timestamp=ts,
                open=float(row[1]),
                high=float(row[2]),
                low=float(row[3]),
                close=float(row[4]),
                volume=float(row[5]),
            ))
        return candles

    @exchange_retry(max_attempts=5)
    async def fetch_ticker(self, symbol: str) -> Ticker:
        raw = await self._exchange.fetch_ticker(symbol)
        return Ticker(
            symbol=symbol,
            bid=float(raw.get("bid") or raw.get("last", 0)),
            ask=float(raw.get("ask") or raw.get("last", 0)),
            last=float(raw.get("last", 0)),
            timestamp=datetime.now(timezone.utc),
        )

    @exchange_retry(max_attempts=3)
    async def fetch_balance(self) -> dict[str, float]:
        raw = await self._exchange.fetch_balance()
        return {
            asset: info["free"]
            for asset, info in raw.items()
            if isinstance(info, dict) and info.get("free", 0) > 0
        }

    @exchange_retry(max_attempts=5)
    async def place_market_order(
        self, symbol: str, side: str, amount: float
    ) -> dict:
        await self._exchange.load_markets()
        amount = float(self._exchange.amount_to_precision(symbol, amount))
        order = await self._exchange.create_order(symbol, "market", side, amount)
        logger.info("Market order placed: %s %s %.6f — id=%s", side, symbol, amount, order["id"])
        return {
            "id": order["id"],
            "symbol": symbol,
            "side": side,
            "type": "market",
            "amount": amount,
            "filled_price": order.get("average") or order.get("price"),
            "status": order.get("status", "open"),
        }

    @exchange_retry(max_attempts=5)
    async def place_limit_order(
        self, symbol: str, side: str, amount: float, price: float
    ) -> dict:
        await self._exchange.load_markets()
        amount = float(self._exchange.amount_to_precision(symbol, amount))
        price = float(self._exchange.price_to_precision(symbol, price))
        order = await self._exchange.create_order(symbol, "limit", side, amount, price)
        return {
            "id": order["id"],
            "symbol": symbol,
            "side": side,
            "type": "limit",
            "amount": amount,
            "price": price,
            "status": order.get("status", "open"),
        }

    @exchange_retry(max_attempts=3)
    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        try:
            await self._exchange.cancel_order(order_id, symbol)
            return True
        except ccxt.OrderNotFound:
            logger.warning("Order %s not found — may already be cancelled", order_id)
            return False

    @exchange_retry(max_attempts=3)
    async def fetch_order(self, order_id: str, symbol: str) -> dict:
        return await self._exchange.fetch_order(order_id, symbol)

    async def close(self) -> None:
        await self._exchange.close()
        logger.info("Binance exchange connection closed")
