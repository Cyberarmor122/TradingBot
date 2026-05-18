"""Simple async pub/sub event bus using asyncio.Queue."""

import asyncio
import logging
from collections import defaultdict
from typing import Any, Callable, Coroutine

logger = logging.getLogger(__name__)

# Event type constants
CANDLE_UPDATED = "CANDLE_UPDATED"
NEWS_FETCHED = "NEWS_FETCHED"
NEWS_CRITICAL = "NEWS_CRITICAL"          # Classifier flagged a breaking-news item
SENTIMENT_SCORED = "SENTIMENT_SCORED"
SIGNAL_GENERATED = "SIGNAL_GENERATED"
THESIS_UPDATED = "THESIS_UPDATED"        # Chief analyst published a new MarketThesis
DECISION_MADE = "DECISION_MADE"          # Analyst approved a signal -> executed
DECISION_REJECTED = "DECISION_REJECTED"  # Analyst vetoed a signal (watchlist push)
ORDER_PLACED = "ORDER_PLACED"
ORDER_FILLED = "ORDER_FILLED"
POSITION_OPENED = "POSITION_OPENED"
POSITION_CLOSED = "POSITION_CLOSED"
RISK_BREACH = "RISK_BREACH"
DAILY_LIMIT_REACHED = "DAILY_LIMIT_REACHED"
HEALTH_WARNING = "HEALTH_WARNING"
BOT_SHUTDOWN = "BOT_SHUTDOWN"

Handler = Callable[[str, Any], Coroutine]


class EventBus:
    """Async publish/subscribe event bus."""

    def __init__(self):
        self._subscribers: dict[str, list[Handler]] = defaultdict(list)

    def subscribe(self, event_type: str, handler: Handler) -> None:
        """Register an async handler for an event type."""
        self._subscribers[event_type].append(handler)
        logger.debug("Subscribed %s to %s", handler.__qualname__, event_type)

    async def publish(self, event_type: str, data: Any = None) -> None:
        """Publish an event to all registered handlers."""
        handlers = self._subscribers.get(event_type, [])
        if not handlers:
            return
        await asyncio.gather(
            *(self._safe_call(h, event_type, data) for h in handlers),
            return_exceptions=True,
        )

    async def _safe_call(self, handler: Handler, event_type: str, data: Any) -> None:
        try:
            await handler(event_type, data)
        except Exception as e:
            logger.error(
                "Event handler %s raised for %s: %s",
                handler.__qualname__,
                event_type,
                e,
                exc_info=True,
            )
