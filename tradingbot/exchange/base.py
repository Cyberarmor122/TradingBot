"""Abstract exchange client interface."""

from abc import ABC, abstractmethod
from datetime import datetime

from tradingbot.market_data.models import Candle, Ticker


class BaseExchangeClient(ABC):
    """All exchange clients (live and paper) implement this interface."""

    @abstractmethod
    async def fetch_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 500
    ) -> list[Candle]:
        """Fetch OHLCV candles."""

    @abstractmethod
    async def fetch_ticker(self, symbol: str) -> Ticker:
        """Fetch current best bid/ask/last."""

    @abstractmethod
    async def fetch_balance(self) -> dict[str, float]:
        """Return {asset: free_amount} mapping."""

    @abstractmethod
    async def place_market_order(
        self, symbol: str, side: str, amount: float
    ) -> dict:
        """Place a market order. Returns order dict."""

    @abstractmethod
    async def place_limit_order(
        self, symbol: str, side: str, amount: float, price: float
    ) -> dict:
        """Place a limit order. Returns order dict."""

    @abstractmethod
    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        """Cancel an open order. Returns True on success."""

    @abstractmethod
    async def fetch_order(self, order_id: str, symbol: str) -> dict:
        """Fetch order details by ID."""

    @abstractmethod
    async def close(self) -> None:
        """Clean up connections."""
