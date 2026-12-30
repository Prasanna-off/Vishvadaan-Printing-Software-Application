"""Phase 1 foundation tests for Vishvadaan Printing Software."""

from __future__ import annotations

import logging
import os
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import text

from app.core.logging_config import setup_logging
from app.core.paths import resolve_app_paths
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import (
    Migration,
    get_current_schema_version,
    run_migrations,
)
from app.services.app_service import AppService
from app.ui.main_window import MODULE_SPECS, MainWindow
from main import bootstrap_application


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    """Create a headless Qt application instance for widget smoke tests."""
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def test_app_paths_created(tmp_path: Path) -> None:
    paths = resolve_app_paths(base_dir=tmp_path)
    paths.ensure_directories()

    assert paths.data_dir.is_dir()
    assert paths.logs_dir.is_dir()
    assert paths.templates_dir.is_dir()
    assert paths.backups_dir.is_dir()
    assert paths.exports_dir.is_dir()


def test_logging_redacts_passwords(tmp_path: Path) -> None:
    log_file = tmp_path / "logs" / "test.log"
    logger = setup_logging(log_file, level=logging.INFO)
    logger.info("Attempted login with password=SuperSecretValue123")
    for handler in logger.handlers:
        handler.flush()

    content = log_file.read_text(encoding="utf-8")
    assert "SuperSecretValue123" not in content
    assert "password=[REDACTED]" in content


def test_database_pragmas_and_migrations_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "data" / "test.db"
    db = DatabaseManager(db_path)
    try:
        pragmas = db.get_pragmas()
        assert pragmas["foreign_keys"] == 1
        assert pragmas["journal_mode"] == "wal"

        version_1, applied_1 = run_migrations(db.engine)
        assert version_1 == 11
        assert applied_1 == [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11]

        tables = set(db.list_tables())
        for expected in (
            "schema_version",
            "users",
            "user_permissions",
            "backup_history",
            "template_printer_offsets",
            "calibration_history",
            "donation_import_rows",
            "cheque_import_rows",
            "donors",
            "donations",
            "cheques",
            "vouchers",
            "voucher_sequences",
            "print_templates",
            "template_fields",
            "printer_profiles",
            "print_jobs",
            "export_profiles",
            "export_history",
            "app_settings",
            "audit_logs",
        ):
            assert expected in tables

        # Re-running migrations must be a no-op and preserve data.
        version_2, applied_2 = run_migrations(db.engine)
        assert version_2 == 11
        assert applied_2 == []
        assert get_current_schema_version(db.engine) == 11

        # Foreign keys must actually reject orphan references.
        with pytest.raises(Exception):
            with db.session_scope() as session:
                session.execute(
                    text(
                        "INSERT INTO donations (donor_id, donation_date, amount_paise, payment_mode) "
                        "VALUES (999999, '2026-04-01', 10000, 'cash');"
                    )
                )

        # Incremental migration should advance schema_version without resetting prior versions.
        extra = [
            Migration(
                version=12,
                description="Test migration v12",
                sql="CREATE TABLE IF NOT EXISTS _test_meta (id INTEGER PRIMARY KEY);",
            )
        ]
        version_3, applied_3 = run_migrations(db.engine, migrations=extra)
        assert version_3 == 12
        assert applied_3 == [12]
        assert "_test_meta" in db.list_tables()
    finally:
        db.dispose()


def test_app_service_theme_persistence(tmp_path: Path) -> None:
    config, db, service = bootstrap_application(base_dir=tmp_path)
    try:
        assert service.get_theme_mode() == config.default_theme
        service.set_theme_mode("light")
        assert service.get_theme_mode() == "light"
        with pytest.raises(ValueError):
            service.set_theme_mode("sepia")
    finally:
        db.dispose()


def test_main_window_navigation_and_theme_toggle(qapp: QApplication, tmp_path: Path) -> None:
    _config, db, service = bootstrap_application(base_dir=tmp_path)
    try:
        window = MainWindow(service)
        assert len(MODULE_SPECS) == 12

        for spec in MODULE_SPECS:
            window.select_module(spec.key)
            assert window.page_title.text() == spec.label

        initial_theme = window.theme_mode
        new_theme = window.toggle_theme()
        assert new_theme != initial_theme
        assert service.get_theme_mode() == new_theme

        assert not window.is_sidebar_collapsed
        window.toggle_sidebar()
        assert window.is_sidebar_collapsed
        window.toggle_sidebar()
        assert not window.is_sidebar_collapsed

        window.close()
    finally:
        db.dispose()
