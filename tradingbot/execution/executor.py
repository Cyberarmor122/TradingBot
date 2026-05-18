"""
Trade executor — routes signals to the exchange (paper or live) after risk checks.

When the analyst Decision Gate is wired in, the executor receives a
TradeSignal AND an AnalystDecision. Only approved decisions reach the
exchange; the rationale string is propagated into the POSITION_OPENED
payload so the Telegram notifier can include it in the alert.
"""

import json
import logging
from typing import Optional

from tradingbot.analyst.models import AnalystDecision
from tradingbot.core.event_bus import EventBus, ORDER_PLACED, POSITION_OPENED, RISK_BREACH
from tradingbot.core.exceptions import RiskError
from tradingbot.core.state import BotState
from tradingbot.exchange.base import BaseExchangeClient
from tradingbot.indicators.calculator import TechnicalSignalBundle
from tradingbot.risk.manager import RiskManager
from tradingbot.storage.repositories import DecisionRepository, PositionRepository, TradeRepository
from tradingbot.strategy.signal_aggregator import TradeSignal
from tradingbot.utils.time_utils import utcnow_iso

logger = logging.getLogger(__name__)


class TradeExecutor:
    """Validates and executes trade signals."""

    def __init__(
        self,
        exchange: BaseExchangeClient,
        risk_manager: RiskManager,
        state: BotState,
        trade_repo: TradeRepository,
        position_repo: PositionRepository,
        event_bus: EventBus,
        decision_repo: Optional[DecisionRepository] = None,
        exchange_id: str = "binance",
        is_paper: bool = True,
    ):
        self._exchange = exchange
        self._risk = risk_manager
        self._state = state
        self._trade_repo = trade_repo
        self._pos_repo = position_repo
        self._decision_repo = decision_repo
        self._bus = event_bus
        self._exchange_id = exchange_id
        self._is_paper = is_paper

    async def process_signal(
        self,
        signal: TradeSignal,
        technical: TechnicalSignalBundle,
        decision: Optional[AnalystDecision] = None,
    ) -> None:
        """Process a trade signal: validate → execute → record.

        If `decision` is provided and not approved, this is a no-op (the
        analyst already logged a veto). If `decision` is None, the executor
        operates in legacy mode and runs only the mechanical risk checks.
        """
        if not self._state.trading_active:
            logger.debug("Trading paused — ignoring %s signal for %s", signal.action, signal.symbol)
            return

        if decision is not None and not decision.approved:
            return  # Veto already recorded by DecisionGate

        if signal.action == "hold":
            return

        # For SELL signals, check we have an open position to close
        if signal.action == "sell" and signal.symbol not in self._state.open_positions:
            logger.debug("[%s] Sell signal but no open position — ignoring", signal.symbol)
            return

        try:
            ticker = await self._exchange.fetch_ticker(signal.symbol)
        except Exception as e:
            logger.error("Could not fetch ticker for %s: %s", signal.symbol, e)
            return

        # Risk validation
        try:
            sizing = await self._risk.validate(signal, ticker, technical.atr)
        except RiskError as e:
            logger.info("[%s] Risk check FAILED: %s", signal.symbol, e)
            await self._bus.publish(RISK_BREACH, {"symbol": signal.symbol, "reason": str(e)})
            return

        # Place order
        quantity = sizing["quantity"]
        try:
            order = await self._exchange.place_market_order(signal.symbol, signal.action, quantity)
        except Exception as e:
            logger.error("[%s] Order placement failed: %s", signal.symbol, e)
            return

        fill_price = order.get("filled_price") or ticker.last

        # Record trade in DB
        trade_record = {
            "exchange": self._exchange_id,
            "symbol": signal.symbol,
            "side": signal.action,
            "order_type": "market",
            "quantity": quantity,
            "price": fill_price,
            "filled_price": fill_price,
            "status": "filled",
            "order_id": order.get("id"),
            "is_paper": 1 if self._is_paper else 0,
            "stop_loss_price": sizing["stop_loss_price"],
            "take_profit_price": sizing["take_profit_price"],
            "filled_at": utcnow_iso(),
            "strategy": "combined",
            "signal_data": json.dumps(signal.signal_data),
        }
        trade_id = await self._trade_repo.insert(trade_record)

        if signal.action == "buy":
            # Open position. Decision rationale rides along so Telegram can
            # surface it; the position row itself stays slim.
            pos = {
                "symbol": signal.symbol,
                "side": "buy",
                "quantity": quantity,
                "entry_price": fill_price,
                "current_price": fill_price,
                "unrealized_pnl": 0.0,
                "stop_loss_price": sizing["stop_loss_price"],
                "take_profit_price": sizing["take_profit_price"],
                "opened_at": utcnow_iso(),
                "trade_id": trade_id,
            }
            await self._pos_repo.upsert(pos)
            self._state.open_positions[signal.symbol] = pos

            event_payload = dict(pos)
            if decision is not None:
                event_payload["rationale"] = decision.rationale
                event_payload["thesis_id"] = decision.thesis_id
                if self._decision_repo is not None and decision.decision_id is not None:
                    try:
                        await self._decision_repo.update_trade_id(
                            decision.decision_id, trade_id,
                        )
                    except Exception as e:
                        logger.error("Failed to link decision -> trade: %s", e)

            await self._bus.publish(POSITION_OPENED, event_payload)
            logger.info(
                "[%s] BOUGHT %.6f @ %.4f | SL=%.4f TP=%.4f",
                signal.symbol, quantity, fill_price,
                sizing["stop_loss_price"], sizing["take_profit_price"],
            )

        elif signal.action == "sell":
            # Close position (manual sell signal)
            existing = self._state.open_positions.get(signal.symbol)
            pnl = 0.0
            if existing:
                entry = existing.get("entry_price", fill_price)
                pnl = (fill_price - entry) * quantity
                self._state.record_trade_result(pnl)

            await self._trade_repo.update_status(trade_id, "filled", pnl=pnl, closed_at=utcnow_iso())
            await self._pos_repo.delete(signal.symbol)
            self._state.open_positions.pop(signal.symbol, None)

            logger.info("[%s] SOLD %.6f @ %.4f | PnL=%.2f USDT", signal.symbol, quantity, fill_price, pnl)

        await self._bus.publish(ORDER_PLACED, trade_record)
