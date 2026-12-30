"""Entry point for Vishvadaan Printing Software (Phase 2)."""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QTimer
from PySide6.QtWidgets import QApplication, QDialog

from app.core.config import AppConfig
from app.core.logging_config import setup_logging
from app.core.session import SessionManager
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import AccountingService
from app.services.app_service import AppService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.backup_service import BackupService
from app.services.calibration_service import CalibrationService
from app.services.cheque_service import ChequeService
from app.services.donation_service import DonationService
from app.services.excel_export_service import ExcelExportService
from app.services.financial_integration_service import FinancialIntegrationService
from app.services.print_service import PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.report_service import ReportService
from app.services.settings_service import SettingsService
from app.services.student_donor_service import DonorMasterService, StudentMasterService
from app.services.template_service import TemplateService
from app.services.voucher_service import VoucherService
from app.ui.auth_dialogs import InitialSetupDialog, LoginDialog
from app.ui.main_window import MainWindow
from app.ui.wheel_guard import install_wheel_guard


class InactivityEventFilter(QObject):
    """Resets the inactivity timer on genuine user input events."""

    _ACTIVITY_EVENTS = frozenset(
        {
            QEvent.Type.MouseButtonPress,
            QEvent.Type.MouseButtonDblClick,
            QEvent.Type.KeyPress,
            QEvent.Type.Wheel,
            QEvent.Type.MouseMove,
        }
    )

    def __init__(self, session_manager: SessionManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.session_manager = session_manager

    def eventFilter(self, _watched: QObject, event: QEvent) -> bool:
        if event.type() in self._ACTIVITY_EVENTS:
            self.session_manager.record_activity()
        return False


def bootstrap_application(
    base_dir: Path | None = None,
) -> tuple[AppConfig, DatabaseManager, AppService]:
    """Initialize app-data directories, logging, SQLite database, and migrations.

    Preserves the Phase 1 signature used by tests.
    """
    config = AppConfig.for_base_dir(base_dir) if base_dir is not None else AppConfig()
    config.paths.ensure_directories()

    setup_logging(
        config.paths.log_file,
        max_bytes=config.log_max_bytes,
        backup_count=config.log_backup_count,
    )
    logger = logging.getLogger("vishvadaan")
    logger.info("Starting %s v%s", config.app_name, config.version)

    db = DatabaseManager(config.paths.db_path, busy_timeout_ms=config.sqlite_busy_timeout_ms)
    current_version, applied = run_migrations(db.engine)
    logger.info(
        "Database ready at %s (schema v%s, newly applied=%s)",
        config.paths.db_path,
        current_version,
        applied,
    )

    service = AppService(config=config, db=db)
    return config, db, service


def build_phase2_services(
    config: AppConfig,
    db: DatabaseManager,
) -> tuple[AuditService, AuthService, SettingsService, BackupService, SessionManager]:
    """Construct Phase 2 application services and the 15-minute session manager."""
    audit = AuditService(db)
    auth = AuthService(db, audit)
    settings = SettingsService(config, db, audit)
    backup = BackupService(db, settings, audit)
    session = SessionManager(timeout_seconds=config.inactivity_timeout_minutes * 60)
    return audit, auth, settings, backup, session


def main() -> int:
    """Launch the native PySide6 desktop app with initial setup, login, and auto-lock."""
    config, db, app_service = bootstrap_application()
    audit_service, auth_service, settings_service, backup_service, session_manager = (
        build_phase2_services(config, db)
    )
    template_service = TemplateService(config, db, audit_service)
    profile_service = PrinterProfileService(db, audit_service)
    calibration_service = CalibrationService(db, profile_service, audit_service)
    print_service = PrintService(db, audit_service)
    accounting_service = AccountingService(db, audit_service)
    financial_integration = FinancialIntegrationService(db, accounting_service)
    student_service = StudentMasterService(db, audit_service)
    donor_service = DonorMasterService(db, audit_service)
    donation_service = DonationService(db, audit_service, financial_integration=financial_integration)
    cheque_service = ChequeService(db, audit_service, financial_integration=financial_integration)
    voucher_service = VoucherService(db, audit_service, financial_integration=financial_integration)
    report_service = ReportService(db, audit_service)
    excel_export_service = ExcelExportService(db, audit_service)

    app = QApplication(sys.argv)
    app.setApplicationName(config.app_name)
    try:
        import ctypes
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("Vishvadaan.PrintingSoftware.v2")
    except Exception:
        pass
    from PySide6.QtGui import QIcon
    from app.ui.theme import get_asset_path
    icon_path = get_asset_path("app_icon.ico")
    if icon_path.exists():
        app.setWindowIcon(QIcon(str(icon_path)))
    app.setApplicationVersion(config.version)
    wheel_guard = install_wheel_guard(app)  # noqa: F841

    current_theme = settings_service.load_settings().theme_mode

    # 1. Secure first-run initial Administrator setup if no accounts exist.
    if not auth_service.has_any_users():
        setup_dlg = InitialSetupDialog(auth_service, theme_mode=current_theme)
        if setup_dlg.exec() != QDialog.DialogCode.Accepted or setup_dlg.created_user is None:
            db.dispose()
            return 0
        session_manager.start_session(setup_dlg.created_user)
    else:
        login_dlg = LoginDialog(auth_service, theme_mode=current_theme)
        if login_dlg.exec() != QDialog.DialogCode.Accepted or login_dlg.authenticated_user is None:
            db.dispose()
            return 0
        session_manager.start_session(login_dlg.authenticated_user)

    window_holder: list[MainWindow] = []
    lock_dialog_open = False

    def prompt_unlock(reason: str | None = None) -> None:
        nonlocal lock_dialog_open
        if lock_dialog_open or not window_holder:
            return
        win = window_holder[0]
        locked_user = session_manager.current_user
        if locked_user is None:
            return
        lock_dialog_open = True
        session_manager.lock()
        win.hide()
        try:
            dlg = LoginDialog(
                auth_service,
                theme_mode=win.theme_mode,
                locked_user=locked_user,
                lock_reason=reason,
            )
            if dlg.exec() == QDialog.DialogCode.Accepted and dlg.authenticated_user is not None:
                session_manager.unlock(dlg.authenticated_user)
                win.refresh_user_badge()
                win.show()
            elif dlg.requested_logout:
                handle_logout()
            else:
                app.quit()
        finally:
            lock_dialog_open = False

    def handle_lock() -> None:
        audit_service.log_event(
            action="session_locked",
            user_id=session_manager.current_user.id if session_manager.current_user else None,
            entity_type="session",
            details={"reason": "manual_lock"},
        )
        prompt_unlock("Application locked manually. Enter your password to resume.")

    def handle_logout() -> None:
        prev = session_manager.end_session()
        auth_service.logout(prev)
        if not window_holder:
            return
        win = window_holder[0]
        win.hide()
        login_dlg = LoginDialog(auth_service, theme_mode=win.theme_mode)
        if login_dlg.exec() == QDialog.DialogCode.Accepted and login_dlg.authenticated_user is not None:
            session_manager.start_session(login_dlg.authenticated_user)
            win.refresh_user_badge()
            win.select_module("dashboard")
            win.show()
        else:
            app.quit()

    window = MainWindow(
        app_service,
        session_manager=session_manager,
        auth_service=auth_service,
        settings_service=settings_service,
        backup_service=backup_service,
        audit_service=audit_service,
        template_service=template_service,
        profile_service=profile_service,
        calibration_service=calibration_service,
        print_service=print_service,
        donation_service=donation_service,
        cheque_service=cheque_service,
        voucher_service=voucher_service,
        report_service=report_service,
        excel_export_service=excel_export_service,
        accounting_service=accounting_service,
        financial_integration=financial_integration,
        student_service=student_service,
        donor_service=donor_service,
        on_lock_requested=handle_lock,
        on_logout_requested=handle_logout,
    )
    window_holder.append(window)

    # Install global inactivity event filter and periodic 15-second timeout check.
    activity_filter = InactivityEventFilter(session_manager, app)
    app.installEventFilter(activity_filter)

    inactivity_timer = QTimer(window)
    inactivity_timer.setInterval(15_000)

    def check_inactivity() -> None:
        if session_manager.check_timeout():
            audit_service.log_event(
                action="session_locked",
                user_id=session_manager.current_user.id if session_manager.current_user else None,
                entity_type="session",
                details={"reason": "inactivity_timeout_15m"},
            )
            prompt_unlock(
                "Session locked after 15 minutes of inactivity. Enter your password to resume."
            )

    inactivity_timer.timeout.connect(check_inactivity)
    inactivity_timer.start()

    try:
        backup_service.ensure_daily_backup()
    except Exception:
        logging.getLogger("vishvadaan").exception("Daily startup backup failed.")
    window.show()

    try:
        return app.exec()
    finally:
        inactivity_timer.stop()
        app.removeEventFilter(activity_filter)
        prev = session_manager.end_session()
        auth_service.logout(prev)
        try:
            backup_service.create_automatic_backup(backup_type="exit")
        except Exception:
            logging.getLogger("vishvadaan").exception("Exit backup failed.")
        db.dispose()
        logging.getLogger("vishvadaan").info("Application shutdown complete.")


if __name__ == "__main__":
    raise SystemExit(main())
