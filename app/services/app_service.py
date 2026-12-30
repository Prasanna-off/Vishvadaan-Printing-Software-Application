"""Thin service layer used by the Phase 1 desktop shell.

Keeps SQL and persistence access out of PySide6 UI widgets.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from app.core.config import AppConfig
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import get_current_schema_version


@dataclass(frozen=True)
class SystemStatus:
    """Snapshot of local runtime and database state shown in the UI."""

    db_path: Path
    schema_version: int
    table_count: int
    foreign_keys_enabled: bool
    journal_mode: str
    log_file: Path
    backups_dir: Path


class AppService:
    """Provides configuration, theme persistence, and database health status."""

    def __init__(self, config: AppConfig, db: DatabaseManager) -> None:
        self.config = config
        self.db = db

    def get_system_status(self) -> SystemStatus:
        """Collect current database and filesystem status for the shell."""
        pragmas = self.db.get_pragmas()
        tables = self.db.list_tables()
        version = get_current_schema_version(self.db.engine)
        return SystemStatus(
            db_path=self.db.db_path,
            schema_version=version,
            table_count=len(tables),
            foreign_keys_enabled=bool(pragmas["foreign_keys"]),
            journal_mode=str(pragmas["journal_mode"]),
            log_file=self.config.paths.log_file,
            backups_dir=self.config.paths.backups_dir,
        )

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        """Read a key from ``app_settings``."""
        with self.db.session_scope() as session:
            value = session.execute(
                text("SELECT setting_value FROM app_settings WHERE setting_key = :key;"),
                {"key": key},
            ).scalar_one_or_none()
        return str(value) if value is not None else default

    def set_setting(self, key: str, value: str) -> None:
        """Insert or update a key in ``app_settings``."""
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO app_settings (setting_key, setting_value, updated_at) "
                    "VALUES (:key, :value, :updated_at) "
                    "ON CONFLICT(setting_key) DO UPDATE SET "
                    "setting_value = excluded.setting_value, "
                    "updated_at = excluded.updated_at;"
                ),
                {"key": key, "value": value, "updated_at": now},
            )

    def get_theme_mode(self) -> str:
        """Return the saved theme mode ('dark' or 'light')."""
        mode = (self.get_setting("theme_mode", self.config.default_theme) or "dark").lower()
        return mode if mode in ("dark", "light") else "dark"

    def set_theme_mode(self, mode: str) -> str:
        """Persist the selected theme mode and return the normalized value."""
        normalized = mode.lower()
        if normalized not in ("dark", "light"):
            raise ValueError(f"Unsupported theme mode: {mode!r}")
        self.set_setting("theme_mode", normalized)
        return normalized
