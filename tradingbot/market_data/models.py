"""Market data models."""

from dataclasses import dataclass
from datetime import datetime


@dataclass
class Candle:
    symbol: str
    timeframe: str
    timestamp: datetime
    open: float
    high: float
    low: float
    close: float
    volume: float

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "timestamp": self.timestamp.isoformat(),
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "close": self.close,
            "volume": self.volume,
        }


@dataclass
class Ticker:
    symbol: str
    bid: float
    ask: float
    last: float
    timestamp: datetime

    @property
    def spread_pct(self) -> float:
        if self.ask == 0:
            return 0.0
        return (self.ask - self.bid) / self.ask

    @property
    def mid(self) -> float:
        return (self.bid + self.ask) / 2
