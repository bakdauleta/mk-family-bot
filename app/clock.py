"""Единственный источник времени. Тесты подменяют его через set_fixed()."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from .config import get_settings

_fixed: datetime | None = None


def tz() -> timezone:
    return timezone(timedelta(hours=get_settings().utc_offset_hours))


def now() -> datetime:
    """Текущее время в Актобе."""
    if _fixed is not None:
        return _fixed
    return datetime.now(tz())


def local(value: datetime) -> datetime:
    """Время из базы в часах Актобе: PostgreSQL отдаёт его в часовом поясе сервера, SQLite без пояса."""
    return value.replace(tzinfo=tz()) if value.tzinfo is None else value.astimezone(tz())


def set_fixed(value: datetime | None) -> None:
    global _fixed
    if value is not None and value.tzinfo is None:
        value = value.replace(tzinfo=tz())
    _fixed = value
