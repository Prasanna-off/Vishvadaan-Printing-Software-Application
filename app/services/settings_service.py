"""Functional settings service backed by SQLite ``app_settings``.

Does not invent stationery dimensions or printer calibration values.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.config import AppConfig
from app.core.permissions import (
    PERM_SETTINGS_MANAGE,
    PERM_SETTINGS_VIEW,
    AuthenticatedUser,
)
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService

DATE_FORMAT_OPTIONS: tuple[str, ...] = (
    "dd-MM-yyyy",
    "dd/MM/yyyy",
    "yyyy-MM-dd",
    "MM-dd-yyyy",
)

MONTH_OPTIONS: tuple[tuple[int, str], ...] = (
    (1, "January"),
    (2, "February"),
    (3, "March"),
    (4, "April"),
    (5, "May"),
    (6, "June"),
    (7, "July"),
    (8, "August"),
    (9, "September"),
    (10, "October"),
    (11, "November"),
    (12, "December"),
)


@dataclass(frozen=True)
class AppSettings:
    """Typed snapshot of configurable Phase 2 application settings."""

    app_name: str
    org_name: str
    org_address: str
    org_phone: str
    org_email: str
    fy_start_month: int
    fy_start_day: int
    fy_end_month: int
    fy_end_day: int
    theme_mode: str
    default_printer: str
    backup_dir: str
    date_format: str
    currency_symbol: str
    currency_code: str
    currency_decimal_places: int


def get_available_printers() -> list[str]:
    """Query installed local/Windows printers without failing in headless environments."""
    try:
        from PySide6.QtPrintSupport import QPrinterInfo

        return sorted(str(name) for name in QPrinterInfo.availablePrinterNames())
    except Exception:
        return []


class SettingsService:
    """Reads and writes persisted settings with RBAC enforcement and audit logging."""

    def __init__(
        self,
        config: AppConfig,
        db: DatabaseManager,
        audit: AuditService,
    ) -> None:
        self.config = config
        self.db = db
        self.audit = audit

    def load_settings(self, actor: AuthenticatedUser | None = None) -> AppSettings:
        """Load typed application settings (checks ``settings.view`` if actor provided)."""
        if actor is not None:
            actor.require_permission(PERM_SETTINGS_VIEW)

        raw = self._read_all_raw()
        return AppSettings(
            app_name=raw.get("app_name", self.config.app_name),
            org_name=raw.get("org_name", ""),
            org_address=raw.get("org_address", ""),
            org_phone=raw.get("org_phone", ""),
            org_email=raw.get("org_email", ""),
            fy_start_month=self._parse_int(raw.get("fy_start_month"), self.config.financial_year_start_month, 1, 12),
            fy_start_day=self._parse_int(raw.get("fy_start_day"), 1, 1, 31),
            fy_end_month=self._parse_int(raw.get("fy_end_month"), 3, 1, 12),
            fy_end_day=self._parse_int(raw.get("fy_end_day"), 31, 1, 31),
            theme_mode=self._normalize_theme(raw.get("theme_mode", self.config.default_theme)),
            default_printer=raw.get("default_printer", ""),
            backup_dir=raw.get("backup_dir", str(self.config.paths.backups_dir)),
            date_format=raw.get("date_format", self.config.default_date_display_format),
            currency_symbol=raw.get("currency_symbol", "₹"),
            currency_code=raw.get("currency_code", "INR"),
            currency_decimal_places=self._parse_int(raw.get("currency_decimal_places"), 2, 0, 2),
        )

    def save_settings(self, actor: AuthenticatedUser, settings: AppSettings) -> None:
        """Validate and persist updated settings (requires ``settings.manage``)."""
        actor.require_permission(PERM_SETTINGS_MANAGE)
        self._validate(settings)

        previous = self.load_settings()
        updates = {
            "app_name": settings.app_name.strip(),
            "org_name": settings.org_name.strip(),
            "org_address": settings.org_address.strip(),
            "org_phone": settings.org_phone.strip(),
            "org_email": settings.org_email.strip(),
            "fy_start_month": str(settings.fy_start_month),
            "fy_start_day": str(settings.fy_start_day),
            "fy_end_month": str(settings.fy_end_month),
            "fy_end_day": str(settings.fy_end_day),
            "theme_mode": self._normalize_theme(settings.theme_mode),
            "default_printer": settings.default_printer.strip(),
            "backup_dir": settings.backup_dir.strip(),
            "date_format": settings.date_format.strip(),
            "currency_symbol": settings.currency_symbol.strip(),
            "currency_code": settings.currency_code.strip().upper(),
            "currency_decimal_places": str(settings.currency_decimal_places),
        }

        prev_map = {
            "app_name": previous.app_name,
            "org_name": previous.org_name,
            "org_address": previous.org_address,
            "org_phone": previous.org_phone,
            "org_email": previous.org_email,
            "fy_start_month": str(previous.fy_start_month),
            "fy_start_day": str(previous.fy_start_day),
            "fy_end_month": str(previous.fy_end_month),
            "fy_end_day": str(previous.fy_end_day),
            "theme_mode": previous.theme_mode,
            "default_printer": previous.default_printer,
            "backup_dir": previous.backup_dir,
            "date_format": previous.date_format,
            "currency_symbol": previous.currency_symbol,
            "currency_code": previous.currency_code,
            "currency_decimal_places": str(previous.currency_decimal_places),
        }

        changed = {
            key: {"old": prev_map[key], "new": val}
            for key, val in updates.items()
            if prev_map[key] != val
        }

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            for key, value in updates.items():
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

        if changed:
            self.audit.log_event(
                action="settings_updated",
                user_id=actor.id,
                entity_type="settings",
                details=changed,
            )

    def get_setting(self, key: str, default: str | None = None) -> str | None:
        with self.db.session_scope() as session:
            value = session.execute(
                text("SELECT setting_value FROM app_settings WHERE setting_key = :key;"),
                {"key": key},
            ).scalar_one_or_none()
        return str(value) if value is not None else default

    def get_ui_scale(self) -> float:
        """Return persisted UI scale factor (0.80 to 1.50, default 1.00)."""
        raw = self.get_setting("ui_scale")
        if not raw:
            return 1.0
        try:
            return round(max(0.80, min(1.50, float(raw))), 2)
        except ValueError:
            return 1.0

    def set_ui_scale(self, scale: float) -> float:
        """Persist UI scale factor (clamped to 0.80–1.50)."""
        clamped = round(max(0.80, min(1.50, float(scale))), 2)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO app_settings (setting_key, setting_value, updated_at) "
                    "VALUES ('ui_scale', :value, :updated_at) "
                    "ON CONFLICT(setting_key) DO UPDATE SET "
                    "setting_value = excluded.setting_value, "
                    "updated_at = excluded.updated_at;"
                ),
                {"value": f"{clamped:.2f}", "updated_at": now},
            )
        return clamped

    def set_theme_mode(self, mode: str, actor: AuthenticatedUser | None = None) -> str:
        """Persist theme toggle; logs an audit event when an actor is authenticated."""
        normalized = self._normalize_theme(mode)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO app_settings (setting_key, setting_value, updated_at) "
                    "VALUES ('theme_mode', :value, :updated_at) "
                    "ON CONFLICT(setting_key) DO UPDATE SET "
                    "setting_value = excluded.setting_value, "
                    "updated_at = excluded.updated_at;"
                ),
                {"value": normalized, "updated_at": now},
            )
        if actor is not None:
            self.audit.log_event(
                action="settings_updated",
                user_id=actor.id,
                entity_type="settings",
                details={"theme_mode": normalized},
            )
        return normalized

    def _read_all_raw(self) -> dict[str, str]:
        with self.db.session_scope() as session:
            rows = session.execute(
                text("SELECT setting_key, setting_value FROM app_settings;")
            ).fetchall()
        return {str(r[0]): str(r[1]) for r in rows}

    @staticmethod
    def _normalize_theme(value: str) -> str:
        v = (value or "dark").strip().lower()
        return v if v in ("dark", "light") else "dark"

    @staticmethod
    def _parse_int(value: str | None, default: int, min_val: int, max_val: int) -> int:
        try:
            parsed = int(value) if value is not None else default
        except ValueError:
            return default
        return max(min_val, min(parsed, max_val))

    @staticmethod
    def _validate(settings: AppSettings) -> None:
        if not settings.app_name.strip():
            raise ValueError("Application name cannot be empty.")
        if not (1 <= settings.fy_start_month <= 12 and 1 <= settings.fy_end_month <= 12):
            raise ValueError("Financial year months must be between 1 and 12.")
        if not (1 <= settings.fy_start_day <= 31 and 1 <= settings.fy_end_day <= 31):
            raise ValueError("Financial year days must be between 1 and 31.")
        if not settings.backup_dir.strip():
            raise ValueError("Backup location cannot be empty.")
        if not settings.date_format.strip():
            raise ValueError("Date display format cannot be empty.")
        if not settings.currency_symbol.strip():
            raise ValueError("Currency symbol cannot be empty.")
        if not settings.currency_code.strip():
            raise ValueError("Currency code cannot be empty.")
        if settings.currency_decimal_places not in (0, 1, 2):
            raise ValueError("Currency decimal places must be 0, 1, or 2.")
