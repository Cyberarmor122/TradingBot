"""Abstract news source interface."""

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional


# Importance levels used by the classifier and by downstream routing.
# Higher values trigger Sonnet sentiment scoring and an immediate thesis
# refresh + re-evaluation of all symbols.
IMPORTANCE_LOW = "low"
IMPORTANCE_NORMAL = "normal"
IMPORTANCE_HIGH = "high"
IMPORTANCE_CRITICAL = "critical"

# Coarse categories — used by the chief analyst to weight news properly.
CATEGORY_CRYPTO = "crypto"
CATEGORY_MACRO = "macro"
CATEGORY_GEOPOLITICS = "geopolitics"
CATEGORY_REGULATION = "regulation"
CATEGORY_OTHER = "other"


@dataclass
class NewsItem:
    source: str
    title: str
    url: str
    summary: Optional[str] = None
    published_at: Optional[datetime] = None
    is_important: bool = False  # Convenience flag (importance in {high, critical})

    # Populated by NewsClassifier before sentiment scoring.
    importance: str = IMPORTANCE_NORMAL
    category: str = CATEGORY_OTHER
    topics: list[str] = field(default_factory=list)  # e.g. ["fed", "war", "etf"]
    classifier_score: float = 0.0  # Raw heuristic weight (informational)

    def to_db_dict(self) -> dict:
        return {
            "source": self.source,
            "url": self.url,
            "title": self.title,
            "summary": self.summary,
            "published_at": self.published_at.isoformat() if self.published_at else None,
            "importance": self.importance,
            "category": self.category,
            "topics": ",".join(self.topics) if self.topics else None,
            "is_important": 1 if self.is_important else 0,
        }


class BaseNewsSource(ABC):
    """All news sources implement this interface."""

    @abstractmethod
    async def fetch(self) -> list[NewsItem]:
        """Fetch the latest news items."""
