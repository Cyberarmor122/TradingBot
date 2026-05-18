"""Data access repositories for all DB tables."""

import json
import logging
from datetime import datetime
from typing import Optional

import aiosqlite

from tradingbot.utils.time_utils import utcnow_iso

logger = logging.getLogger(__name__)


class TradeRepository:
    def __init__(self, conn: aiosqlite.Connection):
        self._conn = conn

    async def insert(self, trade: dict) -> int:
        trade.setdefault("created_at", utcnow_iso())
        cols = ", ".join(trade.keys())
        placeholders = ", ".join(f":{k}" for k in trade.keys())
        async with self._conn.execute(
            f"INSERT INTO trades ({cols}) VALUES ({placeholders})", trade
        ) as cur:
            await self._conn.commit()
            return cur.lastrowid

    async def update_status(self, trade_id: int, status: str, **kwargs) -> None:
        kwargs["status"] = status
        set_clause = ", ".join(f"{k} = :{k}" for k in kwargs)
        kwargs["id"] = trade_id
        await self._conn.execute(
            f"UPDATE trades SET {set_clause} WHERE id = :id", kwargs
        )
        await self._conn.commit()

    async def get_open(self) -> list[aiosqlite.Row]:
        async with self._conn.execute(
            "SELECT * FROM trades WHERE status IN ('pending', 'open')"
        ) as cur:
            return await cur.fetchall()

    async def get_recent(self, limit: int = 10) -> list[aiosqlite.Row]:
        async with self._conn.execute(
            "SELECT * FROM trades ORDER BY created_at DESC LIMIT ?", (limit,)
        ) as cur:
            return await cur.fetchall()


class PositionRepository:
    def __init__(self, conn: aiosqlite.Connection):
        self._conn = conn

    async def upsert(self, position: dict) -> None:
        position.setdefault("updated_at", utcnow_iso())
        cols = ", ".join(position.keys())
        placeholders = ", ".join(f":{k}" for k in position.keys())
        updates = ", ".join(
            f"{k} = excluded.{k}"
            for k in position.keys()
            if k != "symbol"
        )
        await self._conn.execute(
            f"INSERT INTO positions ({cols}) VALUES ({placeholders}) "
            f"ON CONFLICT(symbol) DO UPDATE SET {updates}",
            position,
        )
        await self._conn.commit()

    async def delete(self, symbol: str) -> None:
        await self._conn.execute(
            "DELETE FROM positions WHERE symbol = ?", (symbol,)
        )
        await self._conn.commit()

    async def get_all(self) -> list[aiosqlite.Row]:
        async with self._conn.execute("SELECT * FROM positions") as cur:
            return await cur.fetchall()

    async def get(self, symbol: str) -> Optional[aiosqlite.Row]:
        async with self._conn.execute(
            "SELECT * FROM positions WHERE symbol = ?", (symbol,)
        ) as cur:
            return await cur.fetchone()


class NewsRepository:
    def __init__(self, conn: aiosqlite.Connection):
        self._conn = conn

    async def insert_if_new(self, item: dict) -> bool:
        """Insert a news item; return True if inserted, False if URL already exists.

        Accepts the extended dict produced by NewsItem.to_db_dict() — including
        importance/category/topics/is_important — but tolerates legacy callers
        that omit them.
        """
        item.setdefault("fetched_at", utcnow_iso())
        item.setdefault("importance", None)
        item.setdefault("category", None)
        item.setdefault("topics", None)
        item.setdefault("is_important", 0)
        if item.get("relevant_symbols") and isinstance(item["relevant_symbols"], list):
            item["relevant_symbols"] = json.dumps(item["relevant_symbols"])
        try:
            await self._conn.execute(
                "INSERT OR IGNORE INTO news_items "
                "(source, url, title, summary, published_at, fetched_at, "
                " importance, category, topics, is_important) "
                "VALUES (:source, :url, :title, :summary, :published_at, :fetched_at, "
                "        :importance, :category, :topics, :is_important)",
                item,
            )
            await self._conn.commit()
            async with self._conn.execute("SELECT changes()") as cur:
                row = await cur.fetchone()
                return row[0] == 1
        except Exception as e:
            logger.error("Failed to insert news item: %s", e)
            return False

    async def update_sentiment(
        self,
        url: str,
        score: float,
        confidence: float,
        reasoning: str,
        relevant_symbols: list[str],
    ) -> None:
        await self._conn.execute(
            "UPDATE news_items SET sentiment_score=?, sentiment_confidence=?, "
            "sentiment_reasoning=?, relevant_symbols=? WHERE url=?",
            (score, confidence, reasoning, json.dumps(relevant_symbols), url),
        )
        await self._conn.commit()

    async def get_unscored(self, limit: int = 20) -> list[aiosqlite.Row]:
        # Important items first — they get budgeted Sonnet calls.
        async with self._conn.execute(
            "SELECT * FROM news_items WHERE sentiment_score IS NULL "
            "ORDER BY is_important DESC, fetched_at DESC LIMIT ?",
            (limit,),
        ) as cur:
            return await cur.fetchall()

    async def get_recent_scored(self, hours: float = 2.0) -> list[aiosqlite.Row]:
        async with self._conn.execute(
            "SELECT * FROM news_items WHERE sentiment_score IS NOT NULL "
            "AND fetched_at >= datetime('now', ?) "
            "ORDER BY fetched_at DESC",
            (f"-{hours} hours",),
        ) as cur:
            return await cur.fetchall()

    async def get_recent_classified(
        self, hours: float = 6.0, min_importance: str = "normal", limit: int = 60,
    ) -> list[aiosqlite.Row]:
        """Return classified news within the window, used by the Chief Analyst.

        importance ordering: critical > high > normal > low.
        """
        rank = {"critical": 3, "high": 2, "normal": 1, "low": 0}
        floor = rank.get(min_importance, 1)
        allowed = [k for k, v in rank.items() if v >= floor]
        placeholders = ",".join("?" * len(allowed))
        params: list = [f"-{hours} hours", *allowed, limit]
        async with self._conn.execute(
            f"SELECT * FROM news_items "
            f"WHERE fetched_at >= datetime('now', ?) "
            f"  AND importance IN ({placeholders}) "
            f"ORDER BY "
            f"  CASE importance "
            f"    WHEN 'critical' THEN 3 "
            f"    WHEN 'high'     THEN 2 "
            f"    WHEN 'normal'   THEN 1 "
            f"    ELSE 0 END DESC, "
            f"  fetched_at DESC "
            f"LIMIT ?",
            params,
        ) as cur:
            return await cur.fetchall()

    async def get_top_recent(self, limit: int = 5, hours: float = 6.0) -> list[aiosqlite.Row]:
        """Top-importance recent articles. Used by /topnews Telegram command."""
        async with self._conn.execute(
            "SELECT * FROM news_items "
            "WHERE fetched_at >= datetime('now', ?) "
            "ORDER BY "
            "  CASE importance "
            "    WHEN 'critical' THEN 3 "
            "    WHEN 'high'     THEN 2 "
            "    WHEN 'normal'   THEN 1 "
            "    ELSE 0 END DESC, "
            "  ABS(COALESCE(sentiment_score, 0)) DESC, "
            "  fetched_at DESC "
            "LIMIT ?",
            (f"-{hours} hours", limit),
        ) as cur:
            return await cur.fetchall()


class OHLCVRepository:
    def __init__(self, conn: aiosqlite.Connection):
        self._conn = conn

    async def bulk_insert(self, rows: list[dict]) -> None:
        if not rows:
            return
        await self._conn.executemany(
            "INSERT OR IGNORE INTO ohlcv "
            "(symbol, timeframe, timestamp, open, high, low, close, volume) "
            "VALUES (:symbol, :timeframe, :timestamp, :open, :high, :low, :close, :volume)",
            rows,
        )
        await self._conn.commit()

    async def get_recent(
        self, symbol: str, timeframe: str, limit: int = 500
    ) -> list[aiosqlite.Row]:
        async with self._conn.execute(
            "SELECT * FROM ohlcv WHERE symbol=? AND timeframe=? "
            "ORDER BY timestamp DESC LIMIT ?",
            (symbol, timeframe, limit),
        ) as cur:
            return list(reversed(await cur.fetchall()))

    async def prune_old(self, days: int = 30) -> None:
        """Delete OHLCV rows older than `days` days to save disk space."""
        await self._conn.execute(
            "DELETE FROM ohlcv WHERE timestamp < datetime('now', ?)",
            (f"-{days} days",),
        )
        await self._conn.commit()


class PerformanceRepository:
    def __init__(self, conn: aiosqlite.Connection):
        self._conn = conn

    async def upsert_daily(self, record: dict) -> None:
        cols = ", ".join(record.keys())
        placeholders = ", ".join(f":{k}" for k in record.keys())
        updates = ", ".join(
            f"{k} = excluded.{k}" for k in record.keys() if k != "date"
        )
        await self._conn.execute(
            f"INSERT INTO daily_performance ({cols}) VALUES ({placeholders}) "
            f"ON CONFLICT(date) DO UPDATE SET {updates}",
            record,
        )
        await self._conn.commit()

    async def get_today(self, date_str: str) -> Optional[aiosqlite.Row]:
        async with self._conn.execute(
            "SELECT * FROM daily_performance WHERE date = ?", (date_str,)
        ) as cur:
            return await cur.fetchone()


class ThesisRepository:
    """Stores Chief Analyst MarketThesis records."""

    def __init__(self, conn: aiosqlite.Connection):
        self._conn = conn

    async def insert(self, record: dict) -> int:
        record.setdefault("created_at", utcnow_iso())
        if isinstance(record.get("key_catalysts"), list):
            record["key_catalysts"] = json.dumps(record["key_catalysts"])
        if isinstance(record.get("key_risks"), list):
            record["key_risks"] = json.dumps(record["key_risks"])
        cols = ", ".join(record.keys())
        placeholders = ", ".join(f":{k}" for k in record.keys())
        async with self._conn.execute(
            f"INSERT INTO market_theses ({cols}) VALUES ({placeholders})", record,
        ) as cur:
            await self._conn.commit()
            return cur.lastrowid

    async def get_latest(self) -> Optional[aiosqlite.Row]:
        """Return the most recent thesis even if expired (caller decides)."""
        async with self._conn.execute(
            "SELECT * FROM market_theses ORDER BY created_at DESC LIMIT 1",
        ) as cur:
            return await cur.fetchone()

    async def get_active(self) -> Optional[aiosqlite.Row]:
        """Return the latest thesis that has not yet expired."""
        async with self._conn.execute(
            "SELECT * FROM market_theses WHERE valid_until > datetime('now') "
            "ORDER BY created_at DESC LIMIT 1",
        ) as cur:
            return await cur.fetchone()


class DecisionRepository:
    """Audit trail of every signal evaluated by the Decision Gate."""

    def __init__(self, conn: aiosqlite.Connection):
        self._conn = conn

    async def insert(self, record: dict) -> int:
        record.setdefault("created_at", utcnow_iso())
        if isinstance(record.get("signal_data"), dict):
            record["signal_data"] = json.dumps(record["signal_data"])
        cols = ", ".join(record.keys())
        placeholders = ", ".join(f":{k}" for k in record.keys())
        async with self._conn.execute(
            f"INSERT INTO decisions ({cols}) VALUES ({placeholders})", record,
        ) as cur:
            await self._conn.commit()
            return cur.lastrowid

    async def update_trade_id(self, decision_id: int, trade_id: int) -> None:
        await self._conn.execute(
            "UPDATE decisions SET trade_id = ? WHERE id = ?",
            (trade_id, decision_id),
        )
        await self._conn.commit()

    async def get_latest_for_symbol(self, symbol: str) -> Optional[aiosqlite.Row]:
        async with self._conn.execute(
            "SELECT * FROM decisions WHERE symbol = ? "
            "ORDER BY created_at DESC LIMIT 1",
            (symbol,),
        ) as cur:
            return await cur.fetchone()
