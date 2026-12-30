"""Phase 8.1 tests: A/C Payee diagonal crossing, cheque book leaves, live Dashboard, PDF reports, Excel Export, & title."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.core.permissions import ROLE_GUEST, PermissionDeniedError
from app.domain.templates import PrintTemplateSpec, TemplateFieldSpec, format_crossing_style, parse_crossing_style
from app.infrastructure.printing.physical_renderer import render_template_to_painter
from app.services.calibration_service import CalibrationService
from app.services.cheque_service import ChequeService
from app.services.donation_service import DonationService
from app.services.excel_export_service import ExcelExportService, ExportColumnMapping
from app.services.print_service import PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.report_service import ReportFilters, ReportService
from app.services.template_service import TemplateService
from app.services.voucher_service import VoucherService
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
    templates = TemplateService(config, db, audit)
    profiles = PrinterProfileService(db, audit)
    calibration = CalibrationService(db, profiles, audit)
    printing = PrintService(db, audit)
    donations = DonationService(db, audit)
    cheques = ChequeService(db, audit)
    vouchers = VoucherService(db, audit)
    reports = ReportService(db, audit)
    excel_export = ExcelExportService(db, audit)
    admin = auth.create_initial_admin(
        username="admin", display_name="Admin", password="AdminPassword!1"
    )
    session.start_session(admin)
    return (
        config,
        db,
        app_service,
        audit,
        auth,
        settings,
        backup,
        session,
        templates,
        profiles,
        calibration,
        printing,
        donations,
        cheques,
        vouchers,
        reports,
        excel_export,
        admin,
    )


def test_crossing_diagonal_style_and_rendering(qapp: QApplication) -> None:
    fmt = format_crossing_style(-35.0, 6.0)
    ang, sp = parse_crossing_style(fmt)
    assert ang == pytest.approx(-35.0)
    assert sp == pytest.approx(6.0)

    tpl = PrintTemplateSpec(
        id=1,
        template_type="cheque_front",
        version_number=1,
        template_name="Cheque Front",
        width_mm=213.5,
        height_mm=94.0,
        orientation="landscape",
        fields=[
            TemplateFieldSpec(
                field_key="crossing_mark",
                display_label="Crossing Mark (A/C Payee)",
                x_mm=15.0,
                y_mm=10.0,
                width_mm=38.0,
                height_mm=16.0,
                format_pattern=fmt,
            )
        ],
    )
    img = QImage(600, 300, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.white)
    painter = QPainter(img)
    render_template_to_painter(
        painter,
        tpl,
        {"crossing_mark": "A/C PAYEE ONLY"},
        dpi_x=96.0,
        dpi_y=96.0,
        context={"document_category": "cheque_front", "crossing_enabled": True},
        use_sample_fallback=False,
    )
    painter.end()


def test_cheque_book_100_leaves_1_issued_99_remaining(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, _t, _p, _c, _pr, _d, cheques, _v, _r, _e, admin = _make_env(tmp_path)
    try:
        book = cheques.create_cheque_book(
            admin,
            bank_name="Indian Bank",
            account_label="Main",
            starting_number="000001",
            ending_number="000100",
        )
        assert book.total_leaves == 100
        assert book.remaining_leaves == 100

        # Creating a draft or ready cheque does NOT consume a leaf.
        c1 = cheques.create_cheque(
            admin,
            cheque_book_id=book.id,
            cheque_number="000001",
            cheque_date="2026-12-28",
            payee_name="Payee 1",
            amount_paise=100000,
            cheque_category="other",
        )
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 100

        # Printing alone (without explicit issue) does NOT consume a leaf.
        cheques.mark_cheque_printed(admin, c1.id, side="front")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 100

        # Explicitly mark issued -> 1 used, 99 remaining.
        cheques.set_lifecycle_status(admin, c1.id, "issued")
        b_after = cheques.get_cheque_book(admin, book.id)
        assert b_after.used_leaves == 1
        assert b_after.remaining_leaves == 99

        # Cancelled leaf does NOT become available again -> 98 remaining.
        c2 = cheques.create_cheque(
            admin,
            cheque_book_id=book.id,
            cheque_number="000002",
            cheque_date="2026-12-28",
            payee_name="Payee 2",
            amount_paise=100000,
            cheque_category="other",
        )
        cheques.cancel_cheque(admin, c2.id, reason="Spoiled")
        b_canc = cheques.get_cheque_book(admin, book.id)
        assert b_canc.cancelled_leaves == 1
        assert b_canc.remaining_leaves == 98
    finally:
        db.dispose()


def test_reports_pdf_export_multipage_and_tamil(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, _t, _p, _c, _pr, donations, _chq, _v, reports, _e, admin = _make_env(tmp_path)
    try:
        for i in range(45):
            donations.create_donation(
                admin,
                donor_name=f"பிரசன்னா {i+1}",
                donation_date="2026-05-10",
                amount_paise=100000,
                payment_method="upi",
            )
        rep = reports.run_report(admin, "donation_register", ReportFilters(financial_year="2026-27"))
        pdf_path = reports.export_to_pdf(
            admin,
            rep,
            tmp_path / "donation_register.pdf",
            filters=ReportFilters(financial_year="2026-27"),
        )
        assert pdf_path.is_file()
        assert pdf_path.stat().st_size > 1500
    finally:
        db.dispose()


def test_excel_export_profiles_preview_csv_bom_and_history(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, auth, _s, _b, _sess, _t, _p, _c, _pr, donations, _chq, _v, _r, excel_export, admin = _make_env(tmp_path)
    try:
        donations.create_donation(
            admin,
            donor_name="கண்ணன் கே",
            donation_date="2026-06-01",
            amount_paise=250000,
            payment_method="upi",
            payment_reference="UTR777",
        )
        cols = [
            ExportColumnMapping("donation_date", "Date"),
            ExportColumnMapping("donor_name", "Donor"),
            ExportColumnMapping("amount", "Amount"),
        ]
        prof = excel_export.save_profile(
            admin,
            profile_name="Trust Excel Donations",
            export_type="donation_receipt",
            columns=cols,
        )
        assert prof.profile_name == "Trust Excel Donations"

        prev = excel_export.build_preview(admin, export_type="donation_receipt", columns=cols)
        assert prev.headers == ["Date", "Donor", "Amount"]
        assert len(prev.rows) == 1
        assert prev.rows[0][1] == "கண்ணன் கே"
        assert prev.rows[0][2] == "2500.00"

        csv_file = excel_export.export_csv(admin, prev, tmp_path / "excel_don.csv", profile_id=prof.id)
        assert "கண்ணன் கே" in csv_file.read_text(encoding="utf-8-sig")
        hist = excel_export.list_export_history(admin)
        assert len(hist) == 1
        assert hist[0].row_count == 1

        # Guest cannot save export profiles.
        auth.create_user(admin, username="guest81", display_name="Guest", password="GuestPassword!1", role=ROLE_GUEST)
        guest = auth.authenticate("guest81", "GuestPassword!1")
        with pytest.raises(PermissionDeniedError):
            excel_export.save_profile(guest, profile_name="Blocked", export_type="donation_receipt", columns=cols)
    finally:
        db.dispose()


def test_app_title_and_live_dashboard_smoke(qapp: QApplication, tmp_path: Path) -> None:
    (
        _cfg,
        db,
        app_service,
        audit,
        auth,
        settings,
        backup,
        session,
        templates,
        profiles,
        calibration,
        printing,
        donations,
        cheques,
        vouchers,
        reports,
        excel_export,
        admin,
    ) = _make_env(tmp_path)
    try:
        donations.create_donation(
            admin,
            donor_name="Dashboard Donor",
            donation_date="2026-06-01",
            amount_paise=500000,
            payment_method="cash",
        )
        win = MainWindow(
            app_service,
            session_manager=session,
            auth_service=auth,
            settings_service=settings,
            backup_service=backup,
            audit_service=audit,
            template_service=templates,
            profile_service=profiles,
            calibration_service=calibration,
            print_service=printing,
            donation_service=donations,
            cheque_service=cheques,
            voucher_service=vouchers,
            report_service=reports,
            excel_export_service=excel_export,
            on_lock_requested=lambda: None,
            on_logout_requested=lambda: None,
        )
        assert win.windowTitle() == "Vishvadaan Printing Software"
        assert "phase1" not in win.windowTitle().lower()

        win.select_module("dashboard")
        assert win.live_dashboard_page is not None
        assert win.live_dashboard_page.d_total_amt.text() == "₹5,000.00"

        win.select_module("excel_export")
        assert win.excel_export_page is not None
        win.close()
    finally:
        db.dispose()
