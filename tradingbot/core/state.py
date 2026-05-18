"""Global runtime state shared across components."""

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import date

logger = logging.getLogger(__name__)


@dataclass
class BotState:
    """Mutable runtime state of the trading bot."""

    # Trading control flags
    trading_active: bool = True      # False when paused via Telegram /pause
    shutdown_requested: bool = False

    # Daily P&L tracking
    daily_start_balance: float = 0.0
    daily_realized_pnl: float = 0.0
    daily_trade_count: int = 0
    daily_wins: int = 0
    daily_losses: int = 0
    tracking_date: date = field(default_factory=date.today)

    # Open positions (symbol -> position dict)
    open_positions: dict = field(default_factory=dict)

    # Claude API daily token usage
    claude_tokens_used_today: int = 0

    # Circuit breaker: consecutive exchange errors
    exchange_error_count: int = 0

    # Lock for thread-safe updates
    _lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False)

    def reset_daily_stats(self) -> None:
        self.daily_realized_pnl = 0.0
        self.daily_trade_count = 0
        self.daily_wins = 0
        self.daily_losses = 0
        self.claude_tokens_used_today = 0
        self.tracking_date = date.today()
        logger.info("Daily stats reset for %s", self.tracking_date)

    def record_trade_result(self, pnl: float) -> None:
        self.daily_realized_pnl += pnl
        self.daily_trade_count += 1
        if pnl >= 0:
            self.daily_wins += 1
        else:
            self.daily_losses += 1

    @property
    def position_count(self) -> int:
        return len(self.open_positions)
