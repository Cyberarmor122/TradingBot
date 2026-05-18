"""
Stop-loss and take-profit manager.

Runs every 15 seconds. For each open position, checks the current price
against stop-loss and take-profit levels. Closes positions if triggered.
"""

import logging

from tradingbot.core.event_bus import EventBus, POSITION_CLOSED
from tradingbot.core.state import BotState
from tradingbot.exchange.base import BaseExchangeClient
from tradingbot.storage.repositories import PositionRepository, TradeRepository
from tradingbot.utils.time_utils import utcnow_iso

logger = logging.getLogger(__name__)


class StopManager:
    """Monitors open positions and enforces stop-loss / take-profit."""

    def __init__(
        self,
        exchange: BaseExchangeClient,
        state: BotState,
        position_repo: PositionRepository,
        trade_repo: TradeRepository,
        event_bus: EventBus,
    ):
        self._exchange = exchange
        self._state = state
        self._pos_repo = position_repo
        self._trade_repo = trade_repo
        self._bus = event_bus

    async def check_all(self) -> None:
        """Check every open position against current price."""
        positions = await self._pos_repo.get_all()
        for pos in positions:
            symbol = pos["symbol"]
            try:
                ticker = await self._exchange.fetch_ticker(symbol)
                current_price = ticker.last
            except Exception as e:
                logger.warning("Could not fetch ticker for %s: %s", symbol, e)
                continue

            # Update current price in DB
            pnl = self._calc_pnl(pos, current_price)
            await self._pos_repo.upsert({
                "symbol": symbol,
                "side": pos["side"],
                "quantity": pos["quantity"],
                "entry_price": pos["entry_price"],
                "current_price": current_price,
                "unrealized_pnl": pnl,
                "stop_loss_price": pos["stop_loss_price"],
                "take_profit_price": pos["take_profit_price"],
                "opened_at": pos["opened_at"],
                "trade_id": pos["trade_id"],
            })

            # Check stop-loss
            sl = pos["stop_loss_price"]
            tp = pos["take_profit_price"]
            side = pos["side"]

            triggered = None
            if side == "buy":
                if sl and current_price <= sl:
                    triggered = "stop_loss"
                elif tp and current_price >= tp:
                    triggered = "take_profit"
            else:  # short / sell
                if sl and current_price >= sl:
                    triggered = "stop_loss"
                elif tp and current_price <= tp:
                    triggered = "take_profit"

            if triggered:
                await self._close_position(pos, current_price, triggered)

    async def _close_position(self, pos, current_price: float, reason: str) -> None:
        symbol = pos["symbol"]
        side = "sell" if pos["side"] == "buy" else "buy"
        quantity = pos["quantity"]

        logger.info(
            "[%s] %s triggered @ %.4f (entry=%.4f)",
            symbol, reason.upper(), current_price, pos["entry_price"],
        )

        try:
            order = await self._exchange.place_market_order(symbol, side, quantity)
        except Exception as e:
            logger.error("Failed to close position %s: %s", symbol, e)
            return

        pnl = self._calc_pnl(pos, current_price)
        self._state.record_trade_result(pnl)

        # Update trade record
        if pos["trade_id"]:
            await self._trade_repo.update_status(
                pos["trade_id"],
                "filled",
                pnl=pnl,
                closed_at=utcnow_iso(),
                filled_price=current_price,
            )

        # Remove from positions table
        await self._pos_repo.delete(symbol)

        # Remove from runtime state
        self._state.open_positions.pop(symbol, None)

        await self._bus.publish(POSITION_CLOSED, {
            "symbol": symbol,
            "reason": reason,
            "pnl": pnl,
            "close_price": current_price,
            "entry_price": pos["entry_price"],
        })

    @staticmethod
    def _calc_pnl(pos, current_price: float) -> float:
        qty = pos["quantity"]
        entry = pos["entry_price"]
        if pos["side"] == "buy":
            return (current_price - entry) * qty
        else:
            return (entry - current_price) * qty
