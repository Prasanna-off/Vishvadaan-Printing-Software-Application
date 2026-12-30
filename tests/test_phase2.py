"""Phase 2 tests: Argon2 auth, RBAC, 15-min lock, settings, backup/restore, audit, and UI."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication
from sqlalchemy import text

from app.core.permissions import (
    PERM_BACKUP_CREATE,
    PERM_DATA_READ,
    PERM_SETTINGS_VIEW,
    ROLE_ADMIN,
    ROLE_GUEST,
    ROLE_STAFF,
    PermissionDeniedError,
)
from app.core.security import PasswordPolicyError, hash_password, verify_password
from app.core.session import SessionManager
from app.services.auth_service import (
    AuthenticationError,
    UserManagementError,
)
from app.services.backup_service import BackupError
from app.services.settings_service import AppSettings
from app.ui.auth_dialogs import InitialSetupDialog, LoginDialog
from app.ui.main_window import MainWindow
from main import bootstrap_application, build_phase2_services


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_env(tmp_path: Path):
    config, db, app_service = bootstrap_application(base_dir=tmp_path)
    audit, auth, settings, backup, session = build_phase2_services(config, db)
    return config, db, app_service, audit, auth, settings, backup, session


def test_argon2_password_hashing_and_policy() -> None:
    pw = "StrongTrustPass!2026"
    pw_hash = hash_password(pw)
    assert pw_hash.startswith("$argon2")
    assert pw not in pw_hash
    assert verify_password(pw_hash, pw) is True
    assert verify_password(pw_hash, "WrongPassword123") is False
    assert verify_password("", pw) is False

    with pytest.raises(PasswordPolicyError):
        hash_password("short")
    with pytest.raises(PasswordPolicyError):
        hash_password(" paddedpass ")


def test_initial_admin_setup_login_logout_and_invalid_credentials(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, _settings, _backup, _session = _make_env(tmp_path)
    try:
        assert not auth.has_any_users()
        admin = auth.create_initial_admin(
            username="trustadmin",
            display_name="Trust Administrator",
            password="AdminPassword!1",
        )
        assert auth.has_any_users()
        assert admin.role == ROLE_ADMIN

        # Second initial admin attempt must be rejected.
        with pytest.raises(UserManagementError):
            auth.create_initial_admin(
                username="otheradmin",
                display_name="Other",
                password="AdminPassword!2",
            )

        # Stored DB value must be Argon2 hash, never plaintext.
        with db.session_scope() as s:
            stored_hash = s.execute(
                text("SELECT password_hash FROM users WHERE username = 'trustadmin';")
            ).scalar_one()
        assert stored_hash.startswith("$argon2")
        assert "AdminPassword!1" not in stored_hash

        # Valid login & logout.
        logged_in = auth.authenticate("trustadmin", "AdminPassword!1")
        assert logged_in.username == "trustadmin"
        auth.logout(logged_in)

        # Invalid password & unknown user.
        with pytest.raises(AuthenticationError):
            auth.authenticate("trustadmin", "WrongPassword!9")
        with pytest.raises(AuthenticationError):
            auth.authenticate("ghostuser", "AdminPassword!1")

        # Audit log records events and never stores passwords.
        logs = audit.list_audit_logs(admin)
        actions = {e.action for e in logs}
        assert "initial_admin_created" in actions
        assert "login_success" in actions
        assert "login_failed" in actions
        assert "logout" in actions
        for entry in logs:
            assert "AdminPassword!1" not in (entry.details or "")
            assert "WrongPassword!9" not in (entry.details or "")
    finally:
        db.dispose()


def test_role_permissions_and_unauthorized_actions_enforced_in_services(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, settings, backup, _session = _make_env(tmp_path)
    try:
        admin = auth.create_initial_admin(
            username="admin1", display_name="Admin One", password="AdminPassword!1"
        )
        staff_summary = auth.create_user(
            admin,
            username="staff1",
            display_name="Staff One",
            password="StaffPassword!1",
            role=ROLE_STAFF,
            permissions=[PERM_DATA_READ, PERM_SETTINGS_VIEW, PERM_BACKUP_CREATE],
        )
        auth.create_user(
            admin,
            username="guest1",
            display_name="Guest One",
            password="GuestPassword!1",
            role=ROLE_GUEST,
        )

        staff = auth.authenticate("staff1", "StaffPassword!1")
        guest = auth.authenticate("guest1", "GuestPassword!1")

        # Guest is read-only: cannot manage users, settings, backups, or view audit log.
        with pytest.raises(PermissionDeniedError):
            auth.list_users(guest)
        with pytest.raises(PermissionDeniedError):
            settings.save_settings(guest, settings.load_settings(guest))
        with pytest.raises(PermissionDeniedError):
            backup.create_backup(guest)
        with pytest.raises(PermissionDeniedError):
            audit.list_audit_logs(guest)

        # Staff with assigned permissions can create backup & view settings, not manage users or restore.
        settings.load_settings(staff)
        created_backup = backup.create_backup(staff)
        assert Path(created_backup.file_path).is_file()
        with pytest.raises(PermissionDeniedError):
            auth.list_users(staff)
        with pytest.raises(PermissionDeniedError):
            backup.restore_backup(staff, Path(created_backup.file_path))

        # Admin cannot deactivate the last active admin account.
        with pytest.raises(UserManagementError):
            auth.update_user(
                admin,
                user_id=admin.id,
                display_name="Admin One",
                role=ROLE_ADMIN,
                is_active=False,
            )

        # Deactivating Staff blocks future login.
        auth.update_user(
            admin,
            user_id=staff_summary.id,
            display_name="Staff One",
            role=ROLE_STAFF,
            is_active=False,
            permissions=[PERM_DATA_READ],
        )
        with pytest.raises(AuthenticationError):
            auth.authenticate("staff1", "StaffPassword!1")
    finally:
        db.dispose()


def test_session_15_minute_inactivity_lock() -> None:
    now = [1000.0]
    session = SessionManager(timeout_seconds=15 * 60, clock=lambda: now[0])
    from app.core.permissions import DEFAULT_ROLE_PERMISSIONS, AuthenticatedUser

    user = AuthenticatedUser(
        id=1,
        username="admin",
        display_name="Admin",
        role=ROLE_ADMIN,
        permissions=DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN],
    )
    session.start_session(user)
    assert session.is_active_session

    # Activity at 14 minutes resets the timer.
    now[0] += 14 * 60
    assert not session.check_timeout()
    session.record_activity()

    # 10 minutes after activity -> still active.
    now[0] += 10 * 60
    assert not session.check_timeout()

    # 5 more minutes (15 total since last activity) -> automatically locks.
    now[0] += 5 * 60
    assert session.check_timeout()
    assert session.is_locked
    assert not session.is_active_session

    # Unlock resumes the session.
    session.unlock(user)
    assert session.is_active_session
    assert not session.is_locked

    # Manual lock & logout.
    session.lock()
    assert session.is_locked
    prev = session.end_session()
    assert prev == user
    assert not session.is_authenticated


def test_settings_persistence_and_audit(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, settings, _backup, _session = _make_env(tmp_path)
    try:
        admin = auth.create_initial_admin(
            username="admin", display_name="Admin", password="AdminPassword!1"
        )
        current = settings.load_settings(admin)
        updated = AppSettings(
            app_name="Vishvadaan Office",
            org_name="Vishvadaan Trust",
            org_address="123 Main Street",
            org_phone="044-00000000",
            org_email="office@example.invalid",
            fy_start_month=4,
            fy_start_day=1,
            fy_end_month=3,
            fy_end_day=31,
            theme_mode="light",
            default_printer="Office LaserJet",
            backup_dir=str(tmp_path / "custom_backups"),
            date_format="dd/MM/yyyy",
            currency_symbol="₹",
            currency_code="INR",
            currency_decimal_places=2,
        )
        settings.save_settings(admin, updated)
        reloaded = settings.load_settings(admin)
        assert reloaded == updated

        logs = audit.list_audit_logs(admin)
        assert any(e.action == "settings_updated" for e in logs)
    finally:
        db.dispose()


def test_backup_validate_corrupt_rejection_and_safe_restore(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, settings, backup, _session = _make_env(tmp_path)
    try:
        admin = auth.create_initial_admin(
            username="admin", display_name="Admin", password="AdminPassword!1"
        )
        # Seed a known setting before backup.
        base = settings.load_settings(admin)
        settings.save_settings(
            admin,
            AppSettings(**{**base.__dict__, "org_name": "Original Trust Name"}),
        )

        # Create verified backup.
        rec = backup.create_backup(admin, notes="Before edit")
        assert Path(rec.file_path).is_file()
        assert backup.validate_backup(Path(rec.file_path), expected_sha256=rec.sha256_hash).is_valid

        # Corrupt backup must be rejected without touching live DB.
        corrupt_file = tmp_path / "corrupt.db"
        corrupt_file.write_bytes(b"not a sqlite database")
        assert not backup.validate_backup(corrupt_file).is_valid
        with pytest.raises(BackupError):
            backup.restore_backup(admin, corrupt_file)

        # Modify live DB, verify pre-restore audit events are logged.
        pre_actions = {e.action for e in audit.list_audit_logs(admin)}
        assert "backup_created" in pre_actions
        assert "restore_failed" in pre_actions

        settings.save_settings(
            admin,
            AppSettings(**{**base.__dict__, "org_name": "Modified Trust Name"}),
        )
        assert settings.load_settings(admin).org_name == "Modified Trust Name"

        safety = backup.restore_backup(
            admin,
            Path(rec.file_path),
            expected_sha256=rec.sha256_hash,
        )
        assert Path(safety.file_path).is_file()
        assert safety.backup_type == "pre_restore_safety"

        # Restored DB must have the original org name back.
        assert settings.load_settings(admin).org_name == "Original Trust Name"

        # Post-restore audit log records the restore event itself.
        post_actions = {e.action for e in audit.list_audit_logs(admin)}
        assert "backup_restored" in post_actions
    finally:
        db.dispose()


def test_phase2_dialogs_and_settings_page_smoke(qapp: QApplication, tmp_path: Path) -> None:
    _cfg, db, app_service, audit, auth, settings, backup, session = _make_env(tmp_path)
    try:
        setup_dlg = InitialSetupDialog(auth, theme_mode="dark")
        setup_dlg.close()

        admin = auth.create_initial_admin(
            username="uiadmin", display_name="UI Admin", password="AdminPassword!1"
        )
        session.start_session(admin)

        login_dlg = LoginDialog(auth, theme_mode="light", locked_user=admin)
        login_dlg.close()

        win = MainWindow(
            app_service,
            session_manager=session,
            auth_service=auth,
            settings_service=settings,
            backup_service=backup,
            audit_service=audit,
            on_lock_requested=lambda: None,
            on_logout_requested=lambda: None,
        )
        win.select_module("settings")
        assert win.settings_page is not None
        assert "UI Admin" in win.user_badge.text()
        assert win.settings_page.users_table.rowCount() == 1
        win.close()
    finally:
        db.dispose()
