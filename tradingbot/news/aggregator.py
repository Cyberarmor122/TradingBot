"""News aggregator — collects from all sources, deduplicates, classifies, publishes."""

import logging
from typing import Optional

from tradingbot.core.event_bus import EventBus, NEWS_CRITICAL, NEWS_FETCHED
from tradingbot.news.base import IMPORTANCE_CRITICAL, BaseNewsSource, NewsItem
from tradingbot.news.classifier import NewsClassifier
from tradingbot.storage.repositories import NewsRepository

logger = logging.getLogger(__name__)


class NewsAggregator:
    """Fetches news, deduplicates, classifies, persists, and fires events.

    Two events are emitted per new article:
      - NEWS_FETCHED  for every new article (after classification)
      - NEWS_CRITICAL for items the classifier promoted to importance=critical
        (these short-circuit the 5-minute batch and trigger immediate
        sentiment scoring + thesis refresh).
    """

    def __init__(
        self,
        sources: list[BaseNewsSource],
        news_repo: NewsRepository,
        event_bus: EventBus,
        classifier: Optional[NewsClassifier] = None,
    ):
        self._sources = sources
        self._repo = news_repo
        self._bus = event_bus
        self._classifier = classifier or NewsClassifier()

    async def fetch_and_publish(self) -> None:
        """Fetch all sources, deduplicate, classify, save new items, publish events."""
        all_items: list[NewsItem] = []
        for source in self._sources:
            try:
                items = await source.fetch()
                all_items.extend(items)
            except Exception as e:
                logger.error("Source %s failed: %s", type(source).__name__, e)

        seen_urls: set[str] = set()
        unique_items: list[NewsItem] = []
        for item in all_items:
            if item.url not in seen_urls:
                seen_urls.add(item.url)
                unique_items.append(item)

        # Classify in-process before persistence so the DB row already carries
        # the tags and the downstream consumers can route on them.
        self._classifier.classify_many(unique_items)

        new_count = 0
        critical_count = 0
        for item in unique_items:
            is_new = await self._repo.insert_if_new(item.to_db_dict())
            if not is_new:
                continue
            new_count += 1
            await self._bus.publish(NEWS_FETCHED, item)
            if item.importance == IMPORTANCE_CRITICAL:
                critical_count += 1
                await self._bus.publish(NEWS_CRITICAL, item)

        logger.info(
            "News aggregation: %d total, %d new, %d CRITICAL (from %d sources)",
            len(unique_items), new_count, critical_count, len(self._sources),
        )
