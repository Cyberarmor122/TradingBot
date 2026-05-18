"""Sentiment analysis data models."""

from dataclasses import dataclass, field
from typing import Optional


@dataclass
class SentimentScore:
    url: str
    score: float           # -1.0 (very bearish) to +1.0 (very bullish)
    confidence: float      # 0.0 to 1.0
    reasoning: str
    relevant_symbols: list[str] = field(default_factory=list)

    def is_bullish(self, threshold: float = 0.3) -> bool:
        return self.score >= threshold

    def is_bearish(self, threshold: float = -0.3) -> bool:
        return self.score <= threshold
