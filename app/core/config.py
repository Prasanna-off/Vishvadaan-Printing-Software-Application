"""Application configuration defaults.

No credentials, stationery dimensions, or Excel column mappings are hardcoded here.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from app import __app_name__, __version__
from app.core.paths import AppPaths, resolve_app_paths


@dataclass(frozen=True)
class AppConfig:
    """Immutable runtime configuration for Vishvadaan Printing Software."""

    app_name: str = __app_name__
    version: str = __version__
    default_theme: str = "dark"
    inactivity_timeout_minutes: int = 15
    financial_year_start_month: int = 4  # Configurable; awaiting trust confirmation
    default_date_display_format: str = "dd-MM-yyyy"
    sqlite_busy_timeout_ms: int = 5000
    log_max_bytes: int = 2 * 1024 * 1024  # 2 MB per rotating log file
    log_backup_count: int = 5
    paths: AppPaths = field(default_factory=resolve_app_paths)

    @classmethod
    def for_base_dir(cls, base_dir: Path) -> "AppConfig":
        """Create an isolated config rooted at ``base_dir`` (useful for testing)."""
        return cls(paths=resolve_app_paths(base_dir=base_dir))
