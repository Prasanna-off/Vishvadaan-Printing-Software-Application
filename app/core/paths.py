"""Application path resolution outside the installation directory."""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path


APP_DIR_NAME = "VishvadaanPrinting"


@dataclass(frozen=True)
class AppPaths:
    """Resolved writable filesystem locations for the desktop app."""

    app_data_dir: Path
    data_dir: Path
    db_path: Path
    logs_dir: Path
    log_file: Path
    templates_dir: Path
    backups_dir: Path
    exports_dir: Path

    def ensure_directories(self) -> None:
        """Create required application data directories if missing."""
        for directory in (
            self.app_data_dir,
            self.data_dir,
            self.logs_dir,
            self.templates_dir,
            self.backups_dir,
            self.exports_dir,
        ):
            directory.mkdir(parents=True, exist_ok=True)


def get_project_root() -> Path:
    """Return the root folder containing the source code and resources."""
    return Path(__file__).resolve().parents[2]


def get_schema_sql_path() -> Path:
    """Locate the baseline SQLite schema file."""
    project_root = get_project_root()
    candidates = [
        project_root / "database" / "schema.sql",
        project_root / "Docs" / "database" / "schema.sql",
    ]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    raise FileNotFoundError(
        "Could not locate baseline schema.sql in 'database/schema.sql' or 'Docs/database/schema.sql'."
    )


def resolve_app_paths(base_dir: Path | None = None, backups_dir: Path | None = None) -> AppPaths:
    """Build writable paths under %LOCALAPPDATA%\\VishvadaanPrinting by default.

    Passing ``base_dir`` overrides the root directory (used by tests to isolate state).
    """
    if base_dir is not None:
        root = Path(base_dir).resolve()
    else:
        local_app_data = os.environ.get("LOCALAPPDATA")
        if local_app_data:
            root = Path(local_app_data) / APP_DIR_NAME
        else:
            root = Path.home() / f".{APP_DIR_NAME.lower()}"

    if backups_dir is not None:
        resolved_backups = Path(backups_dir).resolve()
    elif base_dir is not None:
        resolved_backups = root / "backups"
    else:
        user_profile = os.environ.get("USERPROFILE")
        docs_root = Path(user_profile) / "Documents" if user_profile else Path.home() / "Documents"
        resolved_backups = docs_root / "VishvadaanPrintingBackups"

    data_dir = root / "data"
    logs_dir = root / "logs"

    return AppPaths(
        app_data_dir=root,
        data_dir=data_dir,
        db_path=data_dir / "vishvadaan.db",
        logs_dir=logs_dir,
        log_file=logs_dir / "vishvadaan.log",
        templates_dir=root / "templates",
        backups_dir=resolved_backups,
        exports_dir=root / "exports",
    )
