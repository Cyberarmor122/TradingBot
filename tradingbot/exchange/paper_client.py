"""
Paper trading client — simulates orders without hitting a real exchange.

Implements the same interface as the live CCXT client so the rest of the
bot is completely unaware of which mode it is running in.
"""

import logging
import uuid
from datetime import datetime, timezone

from tradingbot.exchange.base import BaseExchangeClient
from tradingbot.market_data.models import Candle, Ticker

logger = logging.getLogger(__name__)


class PaperExchangeClient(BaseExchangeClient):
    """Simulated exchange for paper trading."""

    def __init__(self, initial_balance_usdt: float = 10_000.0, slippage_pct: float = 0.001):
        self._slippage = slippage_pct
        # Balances: {asset: free_amount}
        self._balances: dict[str, float] = {"USDT": initial_balance_usdt}
        # Open orders: {order_id: order_dict}
        self._open_orders: dict[str, dict] = {}
        # Last known prices for each symbol
        self._last_prices: dict[str, float] = {}

    # ------------------------------------------------------------------
    # Interface implementation
    # ------------------------------------------------------------------

    async def fetch_ohlcv(
        self, symbol: str, timeframe: str, limit: int = 500
    ) -> list[Candle]:
        raise NotImplementedError(
            "PaperExchangeClient does not fetch OHLCV — use a real exchange client for market data."
        )

    async def fetch_ticker(self, symbol: str) -> Ticker:
        price = self._last_prices.get(symbol, 0.0)
        return Ticker(
            symbol=symbol,
            bid=price * (1 - self._slippage),
            ask=price * (1 + self._slippage),
            last=price,
            timestamp=datetime.now(timezone.utc),
        )

    async def fetch_balance(self) -> dict[str, float]:
        return dict(self._balances)

    async def place_market_order(
        self, symbol: str, side: str, amount: float
    ) -> dict:
        base, quote = symbol.split("/")
        price = self._last_prices.get(symbol, 0.0)
        if price == 0:
            raise ValueError(f"No price known for {symbol} — cannot simulate market order")

        fill_price = price * (1 + self._slippage) if side == "buy" else price * (1 - self._slippage)
        cost = amount * fill_price

        if side == "buy":
            if self._balances.get(quote, 0.0) < cost:
                raise ValueError(f"Insufficient {quote} balance ({self._balances.get(quote, 0):.2f} < {cost:.2f})")
            self._balances[quote] = self._balances.get(quote, 0.0) - cost
            self._balances[base] = self._balances.get(base, 0.0) + amount
        else:
            if self._balances.get(base, 0.0) < amount:
                raise ValueError(f"Insufficient {base} balance")
            self._balances[base] = self._balances.get(base, 0.0) - amount
            self._balances[quote] = self._balances.get(quote, 0.0) + cost

        order = self._make_order(symbol, side, "market", amount, fill_price, "filled")
        logger.info(
            "[PAPER] %s %s %.6f %s @ %.4f USDT (cost %.2f)",
            side.upper(), symbol, amount, base, fill_price, cost,
        )
        return order

    async def place_limit_order(
        self, symbol: str, side: str, amount: float, price: float
    ) -> dict:
        order = self._make_order(symbol, side, "limit", amount, price, "open")
        self._open_orders[order["id"]] = order
        logger.info("[PAPER] Limit %s %s %.6f @ %.4f", side.upper(), symbol, amount, price)
        return order

    async def cancel_order(self, order_id: str, symbol: str) -> bool:
        if order_id in self._open_orders:
            self._open_orders.pop(order_id)
            logger.info("[PAPER] Cancelled order %s", order_id)
            return True
        return False

    async def fetch_order(self, order_id: str, symbol: str) -> dict:
        return self._open_orders.get(order_id, {"id": order_id, "status": "unknown"})

    async def close(self) -> None:
        logger.info("[PAPER] Exchange client closed. Final balances: %s", self._balances)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def update_price(self, symbol: str, price: float) -> None:
        """Called by market data fetcher to keep last price current."""
        self._last_prices[symbol] = price
        self._check_limit_orders(symbol, price)

    def _check_limit_orders(self, symbol: str, price: float) -> None:
        """Simulate limit order fills when price crosses the limit."""
        to_fill = []
        for oid, order in self._open_orders.items():
            if order["symbol"] != symbol:
                continue
            if order["side"] == "buy" and price <= order["price"]:
                to_fill.append(oid)
            elif order["side"] == "sell" and price >= order["price"]:
                to_fill.append(oid)
        for oid in to_fill:
            order = self._open_orders.pop(oid)
            order["status"] = "filled"
            order["filled"] = order["amount"]
            order["filled_price"] = order["price"]
            logger.info("[PAPER] Limit order %s filled at %.4f", oid, order["price"])

    def _make_order(
        self, symbol: str, side: str, order_type: str, amount: float, price: float, status: str
    ) -> dict:
        return {
            "id": str(uuid.uuid4()),
            "symbol": symbol,
            "side": side,
            "type": order_type,
            "amount": amount,
            "price": price,
            "filled": amount if status == "filled" else 0.0,
            "filled_price": price if status == "filled" else None,
            "status": status,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "is_paper": True,
        }

    def get_portfolio_value(self, prices: dict[str, float]) -> float:
        """Estimate total portfolio value in USDT."""
        total = self._balances.get("USDT", 0.0)
        for asset, amount in self._balances.items():
            if asset == "USDT":
                continue
            symbol = f"{asset}/USDT"
            if symbol in prices:
                total += amount * prices[symbol]
        return total
