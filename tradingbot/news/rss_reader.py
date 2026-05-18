"""RSS/Atom feed reader using feedparser."""

import asyncio
import gc
import logging
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Optional

import feedparser

from tradingbot.news.base import BaseNewsSource, NewsItem

logger = logging.getLogger(__name__)

MAX_ITEMS_PER_FEED = 10  # 24 feeds × 10 = 240 articles max per cycle


class RSSSource(BaseNewsSource):
    """Reads one or more RSS/Atom feeds."""

    def __init__(self, feed_urls: list[str]):
        self._feed_urls = feed_urls

    async def fetch(self) -> list[NewsItem]:
        items: list[NewsItem] = []
        for url in self._feed_urls:
            try:
                feed_items = await asyncio.to_thread(self._parse_feed, url)
                items.extend(feed_items)
            except Exception as e:
                logger.error("RSS fetch failed for %s: %s", url, e)
        logger.info("RSS: fetched %d items from %d feeds", len(items), len(self._feed_urls))
        gc.collect()  # Free feedparser objects after bulk fetch
        return items

    def _parse_feed(self, url: str) -> list[NewsItem]:
        feed = feedparser.parse(url)
        items = []
        source_name = feed.feed.get("title", url)[:30]
        entries = feed.entries[:MAX_ITEMS_PER_FEED]
        del feed  # Sofort freigeben — feedparser-Objekte sind gross
        for entry in entries:
            link = entry.get("link", "")
            title = entry.get("title", "")
            summary = entry.get("summary", "")
            if not link or not title:
                continue

            published_at: Optional[datetime] = None
            for field in ("published", "updated"):
                val = entry.get(field)
                if val:
                    try:
                        published_at = parsedate_to_datetime(val).astimezone(timezone.utc)
                        break
                    except Exception:
                        try:
                            published_at = datetime(*entry.get(f"{field}_parsed", [])[:6], tzinfo=timezone.utc)
                            break
                        except Exception:
                            pass

            items.append(
                NewsItem(
                    source=f"rss:{source_name}",
                    title=title,
                    url=link,
                    summary=summary[:500] if summary else None,
                    published_at=published_at,
                    is_important=False,
                )
            )
        return items
