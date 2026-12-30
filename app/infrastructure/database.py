"""SQLite engine and SQLAlchemy session management."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, text
from sqlalchemy.orm import Session, sessionmaker


def create_sqlite_engine(db_path: Path, *, busy_timeout_ms: int = 5000) -> Engine:
    """Create a SQLAlchemy engine configured for safe single-PC SQLite operation.

    Enforces foreign keys, WAL journaling mode, and busy timeout on every connection.
    """
    db_path.parent.mkdir(parents=True, exist_ok=True)
    url = f"sqlite:///{db_path.resolve().as_posix()}"

    engine = create_engine(
        url,
        future=True,
        connect_args={"check_same_thread": False},
    )

    @event.listens_for(engine, "connect")
    def _configure_sqlite_connection(dbapi_connection: Any, _connection_record: Any) -> None:
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON;")
            cursor.execute("PRAGMA journal_mode = WAL;")
            cursor.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
        finally:
            cursor.close()

    return engine


class DatabaseManager:
    """Owns the SQLAlchemy engine and session factory for the application."""

    def __init__(self, db_path: Path, *, busy_timeout_ms: int = 5000) -> None:
        self.db_path = db_path
        self.busy_timeout_ms = busy_timeout_ms
        self.engine = create_sqlite_engine(db_path, busy_timeout_ms=busy_timeout_ms)
        self._session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
            future=True,
        )

    @contextmanager
    def session_scope(self) -> Iterator[Session]:
        """Provide a transactional SQLAlchemy session scope."""
        session = self._session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def get_pragmas(self) -> dict[str, Any]:
        """Return key SQLite runtime pragmas for diagnostics and tests."""
        with self.engine.connect() as conn:
            foreign_keys = conn.execute(text("PRAGMA foreign_keys;")).scalar_one()
            journal_mode = conn.execute(text("PRAGMA journal_mode;")).scalar_one()
            busy_timeout = conn.execute(text("PRAGMA busy_timeout;")).scalar_one()
        return {
            "foreign_keys": int(foreign_keys),
            "journal_mode": str(journal_mode).lower(),
            "busy_timeout": int(busy_timeout),
        }

    def list_tables(self) -> list[str]:
        """Return user table names in alphabetical order."""
        with self.engine.connect() as conn:
            rows = conn.execute(
                text(
                    "SELECT name FROM sqlite_master "
                    "WHERE type = 'table' AND name NOT LIKE 'sqlite_%' "
                    "ORDER BY name;"
                )
            ).fetchall()
        return [str(row[0]) for row in rows]

    def dispose(self) -> None:
        """Close pooled database connections."""
        self.engine.dispose()
