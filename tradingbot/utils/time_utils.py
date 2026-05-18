"""UTC time helpers."""

from datetime import datetime, timezone


def utcnow() -> datetime:
    """Return the current UTC datetime (timezone-aware)."""
    return datetime.now(timezone.utc)


def utcnow_iso() -> str:
    """Return current UTC time as ISO-8601 string."""
    return utcnow().isoformat()


def from_iso(s: str) -> datetime:
    """Parse an ISO-8601 string to a timezone-aware datetime."""
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


def seconds_ago(dt: datetime) -> float:
    """Return how many seconds ago the given datetime was."""
    return (utcnow() - dt).total_seconds()
