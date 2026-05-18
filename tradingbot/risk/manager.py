"""
Risk manager — validates every potential trade through 7 sequential checks.

Each check either passes (returns None) or raises a RiskError subclass.
"""

import logging

from tradingbot.core.exceptions import (
    DailyLossLimitError,
    PositionLimitError,
    PositionSizeError,
    SpreadError,
    VolatilityError,
)
from tradingbot.core.state import BotState
from tradingbot.exchange.base import BaseExchangeClient
from tradingbot.market_data.models import Ticker
from tradingbot.strategy.signal_aggregator import TradeSignal

logger = logging.getLogger(__name__)

# Highly correlated asset pairs — reduce size when both held
CORRELATED_PAIRS = [{"BTC", "ETH"}]


class RiskManager:
    """Pre-trade risk validation pipeline."""

    def __init__(
        self,
        state: BotState,
        exchange: BaseExchangeClient,
        daily_loss_limit_pct: float = 0.05,
        max_positions: int = 3,
        max_position_pct: float = 0.05,
        max_spread_pct: float = 0.003,
        max_atr_pct: float = 0.05,
        stop_loss_pct: float = 0.02,
        take_profit_pct: float = 0.04,
        correlation_size_reduction: float = 0.5,
    ):
        self._state = state
        self._exchange = exchange
        self._daily_loss_limit_pct = daily_loss_limit_pct
        self._max_positions = max_positions
        self._max_position_pct = max_position_pct
        self._max_spread_pct = max_spread_pct
        self._max_atr_pct = max_atr_pct
        self._stop_loss_pct = stop_loss_pct
        self._take_profit_pct = take_profit_pct
        self._correlation_reduction = correlation_size_reduction

    async def validate(
        self,
        signal: TradeSignal,
        ticker: Ticker,
        atr: float,
    ) -> dict:
        """
        Run all checks. Returns a dict with position sizing details on success.
        Raises a RiskError subclass on failure.
        """
        price = ticker.last

        # 1. Daily loss limit
        self._check_daily_loss()

        # 2. Maximum concurrent positions (only for new buys)
        if signal.action == "buy":
            self._check_position_limit(signal.symbol)

        # 3. Spread check
        self._check_spread(ticker, signal.symbol)

        # 4. Volatility filter
        self._check_volatility(atr, price, signal.symbol)

        # 5. Compute position size
        quantity = await self._compute_quantity(signal.symbol, price)

        # 6. Correlation risk adjustment
        quantity = self._adjust_for_correlation(signal.symbol, quantity)

        if quantity <= 0:
            raise PositionSizeError(f"Computed quantity <= 0 for {signal.symbol}")

        stop_loss_price = price * (1 - self._stop_loss_pct) if signal.action == "buy" else price * (1 + self._stop_loss_pct)
        take_profit_price = price * (1 + self._take_profit_pct) if signal.action == "buy" else price * (1 - self._take_profit_pct)

        logger.info(
            "[%s] Risk check PASSED: qty=%.6f sl=%.4f tp=%.4f",
            signal.symbol, quantity, stop_loss_price, take_profit_price,
        )
        return {
            "quantity": quantity,
            "stop_loss_price": stop_loss_price,
            "take_profit_price": take_profit_price,
        }

    # ------------------------------------------------------------------
    # Individual checks
    # ------------------------------------------------------------------

    def _check_daily_loss(self) -> None:
        if self._state.daily_start_balance <= 0:
            return
        loss_pct = -self._state.daily_realized_pnl / self._state.daily_start_balance
        if loss_pct >= self._daily_loss_limit_pct:
            raise DailyLossLimitError(
                f"Daily loss limit reached: {loss_pct:.1%} >= {self._daily_loss_limit_pct:.1%}"
            )

    def _check_position_limit(self, symbol: str) -> None:
        if symbol in self._state.open_positions:
            raise PositionLimitError(f"Already holding {symbol}")
        if self._state.position_count >= self._max_positions:
            raise PositionLimitError(
                f"Max positions ({self._max_positions}) reached"
            )

    def _check_spread(self, ticker: Ticker, symbol: str) -> None:
        if ticker.spread_pct > self._max_spread_pct:
            raise SpreadError(
                f"{symbol} spread {ticker.spread_pct:.3%} > max {self._max_spread_pct:.3%}"
            )

    def _check_volatility(self, atr: float, price: float, symbol: str) -> None:
        if price > 0 and atr / price > self._max_atr_pct:
            raise VolatilityError(
                f"{symbol} ATR/price ratio {atr/price:.3%} exceeds max {self._max_atr_pct:.3%}"
            )

    async def _compute_quantity(self, symbol: str, price: float) -> float:
        balances = await self._exchange.fetch_balance()
        usdt = balances.get("USDT", 0.0)
        allocation = usdt * self._max_position_pct
        quantity = allocation / price if price > 0 else 0.0
        return quantity

    def _adjust_for_correlation(self, symbol: str, quantity: float) -> float:
        base = symbol.split("/")[0]
        for corr_set in CORRELATED_PAIRS:
            if base not in corr_set:
                continue
            others = corr_set - {base}
            for other in others:
                other_symbol = f"{other}/USDT"
                if other_symbol in self._state.open_positions:
                    logger.info(
                        "Correlation adjustment: %s and %s — reducing size by %.0f%%",
                        base, other, (1 - self._correlation_reduction) * 100,
                    )
                    return quantity * self._correlation_reduction
        return quantity
