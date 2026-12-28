"""Подключение к базе. SQLite локально, PostgreSQL на сервере, код один и тот же."""
from __future__ import annotations

from contextlib import contextmanager
from typing import Iterator

from sqlalchemy import create_engine, event, inspect, text
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from .config import get_settings


class Base(DeclarativeBase):
    pass


_engine = None
_factory: sessionmaker | None = None


def init_engine(url: str | None = None):
    global _engine, _factory
    url = url or get_settings().sqlalchemy_url
    kwargs: dict = {"pool_pre_ping": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False, "timeout": 15}
    _engine = create_engine(url, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(_engine, "connect")
        def _pragma(conn, _):
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA journal_mode=WAL")

    _factory = sessionmaker(_engine, expire_on_commit=False)
    return _engine


def create_tables() -> None:
    """Создаёт таблицы и добавляет новые колонки в уже работающую базу, не трогая заказы."""
    Base.metadata.create_all(engine())
    have = {t: {c["name"] for c in inspect(engine()).get_columns(t)} for t in Base.metadata.tables}
    with engine().begin() as conn:
        for name, table in Base.metadata.tables.items():
            for col in table.columns:
                if col.name not in have[name] and col.nullable:
                    conn.execute(text(f'ALTER TABLE {name} ADD COLUMN {col.name} {col.type.compile(engine().dialect)}'))


def engine():
    if _engine is None:
        init_engine()
    return _engine


@contextmanager
def session_scope() -> Iterator[Session]:
    if _factory is None:
        init_engine()
    session = _factory()
    try:
        yield session
        session.commit()
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
