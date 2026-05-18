"""Async SQLite database connection and migration management."""

import logging
from pathlib import Path

import aiosqlite

logger = logging.getLogger(__name__)

_SCHEMA_FILE = Path(__file__).parent / "schema.sql"


# Columns added after the original schema. Each entry is the DDL fragment
# that follows "ALTER TABLE <table> ADD COLUMN ...".
# We only add columns that are missing, so this is safe to run on every boot.
_ADDITIVE_COLUMNS: dict[str, list[tuple[str, str]]] = {
    "news_items": [
        ("importance",   "TEXT"),
        ("category",     "TEXT"),
        ("topics",       "TEXT"),
        ("is_important", "INTEGER DEFAULT 0"),
    ],
}


# Indexes that depend on columns added by the additive migration. Created
# AFTER columns are guaranteed to exist.
_POST_MIGRATION_INDEXES: tuple[tuple[str, str], ...] = (
    ("idx_news_importance",
     "CREATE INDEX IF NOT EXISTS idx_news_importance ON news_items(importance, fetched_at)"),
)


async def _apply_additive_migrations(conn: aiosqlite.Connection) -> None:
    """Idempotently add new columns to existing tables, then create the
    indexes that depend on them.

    SQLite does not support `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`,
    so we inspect PRAGMA table_info first.
    """
    for table, columns in _ADDITIVE_COLUMNS.items():
        async with conn.execute(f"PRAGMA table_info({table})") as cur:
            existing = {row[1] for row in await cur.fetchall()}  # row[1] = column name
        if not existing:
            # Table doesn't exist yet — schema script will create it with the
            # new columns already in place. No migration needed.
            continue
        for col_name, col_decl in columns:
            if col_name in existing:
                continue
            try:
                await conn.execute(
                    f"ALTER TABLE {table} ADD COLUMN {col_name} {col_decl}"
                )
                logger.info("Migration: added %s.%s", table, col_name)
            except Exception as e:
                logger.error("Migration failed for %s.%s: %s", table, col_name, e)

    for name, ddl in _POST_MIGRATION_INDEXES:
        try:
            await conn.execute(ddl)
        except Exception as e:
            logger.error("Migration: index %s failed: %s", name, e)

    await conn.commit()


async def init_db(db_path: Path) -> aiosqlite.Connection:
    """Open the SQLite database, apply schema, and return the connection."""
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = await aiosqlite.connect(str(db_path))
    conn.row_factory = aiosqlite.Row

    # Performance settings
    await conn.execute("PRAGMA journal_mode=WAL")
    await conn.execute("PRAGMA synchronous=NORMAL")
    await conn.execute("PRAGMA foreign_keys=ON")
    await conn.execute("PRAGMA temp_store=MEMORY")

    # Apply schema (idempotent — uses CREATE IF NOT EXISTS)
    schema = _SCHEMA_FILE.read_text()
    await conn.executescript(schema)
    await conn.commit()

    # Apply additive column migrations for pre-existing DBs.
    await _apply_additive_migrations(conn)

    logger.info("Database initialised at %s", db_path)
    return conn


async def close_db(conn: aiosqlite.Connection) -> None:
    """Flush and close the database connection."""
    await conn.commit()
    await conn.close()
    logger.info("Database connection closed")
