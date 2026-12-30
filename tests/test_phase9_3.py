"""Phase 9.3 Regression Tests: UI Scaling Persistence, Zoom Levels, and Cheque Confirmations."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from app.core.paths import resolve_app_paths

from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.cheque_service import ChequeService
from app.services.settings_service import SettingsService
from app.ui.theme import clamp_ui_scale, get_stylesheet


def _setup_isolated_db(tmp_path: Path) -> tuple[DatabaseManager, AuditService, AuthService, SettingsService, ChequeService]:
    db = DatabaseManager(tmp_path / "phase9_3.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    auth.create_initial_admin(username="admin", display_name="Admin User", password="Admin@1234")
    config = SimpleNamespace(paths=resolve_app_paths(base_dir=tmp_path))
    settings = SettingsService(config, db, audit)
    cheques = ChequeService(db, audit)
    return db, audit, auth, settings, cheques


def test_ui_scale_clamping_and_stylesheet_scaling() -> None:
    assert clamp_ui_scale(0.50) == 0.80
    assert clamp_ui_scale(1.00) == 1.00
    assert clamp_ui_scale(2.00) == 1.50

    qss_100 = get_stylesheet("dark", scale=1.0)
    qss_150 = get_stylesheet("dark", scale=1.5)
    assert "font-size: 10pt;" in qss_100
    assert "font-size: 15pt;" in qss_150


def test_ui_scale_persists_across_restarts(tmp_path: Path) -> None:
    db_path = tmp_path / "persist.db"
    config = SimpleNamespace(paths=resolve_app_paths(base_dir=tmp_path))
    db1 = DatabaseManager(db_path)
    run_migrations(db1.engine)
    s1 = SettingsService(config, db1, AuditService(db1))
    assert s1.get_ui_scale() == 1.0
    assert s1.set_ui_scale(1.30) == 1.30
    db1.engine.dispose()

    db2 = DatabaseManager(db_path)
    s2 = SettingsService(config, db2, AuditService(db2))
    assert s2.get_ui_scale() == 1.30
    db2.engine.dispose()


def test_cheque_ready_and_issued_leaf_consumption(tmp_path: Path) -> None:
    _, _, auth, _, cheques = _setup_isolated_db(tmp_path)
    admin = auth.authenticate("admin", "Admin@1234")

    book = cheques.create_cheque_book(
        admin,
        bank_name="Indian Bank",
        account_label="Main",
        starting_number="100001",
        ending_number="100010",
    )
    assert book.remaining_leaves == 10

    chq = cheques.create_cheque(
        admin,
        cheque_book_id=book.id,
        cheque_number="100001",
        cheque_date="2026-12-28",
        payee_name="A. M. Jain College",
        amount_paise=250000,
        cheque_category="Other",
    )

    # Mark Ready does not consume a leaf
    ready_chq = cheques.set_lifecycle_status(admin, chq.id, "ready")
    assert ready_chq.lifecycle_status == "ready"
    assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 10

    # Mark Issued consumes exactly 1 leaf
    issued_chq = cheques.set_lifecycle_status(admin, chq.id, "issued")
    assert issued_chq.status == "issued"
    assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 9
