"""Tests for Phase 7.1 (Voucher Presets, Mapping & Delete) and Phase 8 (Reports, Analytics & Exports)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from openpyxl import load_workbook
from PySide6.QtWidgets import QApplication

from app.core.permissions import ROLE_STAFF, PermissionDeniedError
from app.services.calibration_service import CalibrationService
from app.services.cheque_service import ChequeService
from app.services.donation_service import DonationService
from app.services.print_service import PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.report_service import REPORT_TYPES, ReportFilters, ReportService
from app.services.template_service import TemplateService
from app.services.voucher_service import (
    VoucherError,
    VoucherService,
    build_voucher_field_data,
    generate_voucher_description,
    previous_month_label,
)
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
        admin,
    )


def test_phase7_1_description_presets_and_year_transition() -> None:
    # Honorarium weekday calculation (2026-12-28 is Monday)
    hon = generate_voucher_description(
        "honorarium",
        paid_to="Dr. Kumar",
        voucher_date_iso="2026-12-28",
        work_date_iso="2026-12-28",
    )
    assert hon == "Honorarium paid to Dr. Kumar for working on 28-12-2026 (Monday)."

    # Salary previous month including January -> December previous year transition
    assert previous_month_label("2026-01-15") == "December 2025"
    assert previous_month_label("2026-12-28") == "November 2026"
    sal = generate_voucher_description("salary", paid_to="Lakshmi", voucher_date_iso="2026-01-05")
    assert sal == "Salary paid to Lakshmi for the month of December 2025."

    # Rent, Travel, Reimbursement, Other
    assert generate_voucher_description("rent", paid_to="Owner", voucher_date_iso="2026-04-01", month_period="March 2026") == (
        "Rent paid to Owner for March 2026."
    )
    assert generate_voucher_description("travel", paid_to="Ravi", voucher_date_iso="2026-04-01", details="Audit visit") == (
        "Travel/Conveyance expenses paid to Ravi for Audit visit."
    )
    assert generate_voucher_description("reimbursement", paid_to="Meena", voucher_date_iso="2026-04-01", details="Printing") == (
        "Reimbursement paid to Meena towards Printing."
    )
    assert generate_voucher_description("other", paid_to="Anyone", voucher_date_iso="2026-04-01") == ""


def test_phase7_1_voucher_mapping_and_safe_deletion(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, _s, _b, _sess, _t, _p, _c, _pr, _d, cheques, vouchers, _r, admin = _make_env(tmp_path)
    try:
        cp1 = vouchers.create_voucher(
            admin,
            category="CP",
            voucher_date="2026-12-28",
            payee_or_source="Dr. Kumar",
            amount_paise=300000,
            payment_mode="cash",
            purpose="Honorarium paid to Dr. Kumar for working on 28-12-2026 (Monday).",
        )
        mapped = build_voucher_field_data(cp1)
        assert mapped["voucher_heading"] == "CASH PAYMENT VOUCHER"
        assert mapped["voucher_number"] == "CP/001"
        assert mapped["paid_to"] == "Dr. Kumar"
        assert mapped["payee"] == "Dr. Kumar"
        assert mapped["amount_digits"] == "3,000.00"
        assert mapped["amount_words"] == "Rupees Three Thousand Only"
        assert "Monday" in mapped["description"]

        # Staff cannot delete voucher.
        auth.create_user(admin, username="staff8", display_name="Staff", password="StaffPassword!1", role=ROLE_STAFF)
        staff = auth.authenticate("staff8", "StaffPassword!1")
        with pytest.raises(PermissionDeniedError):
            vouchers.delete_voucher(staff, cp1.id, reason="Unauthorized")

        # Missing reason blocked.
        with pytest.raises(VoucherError):
            vouchers.delete_voucher(admin, cp1.id, reason=" ")

        # Eligible unprinted, unlinked voucher deleted & audit preserved; sequence NOT reused.
        vouchers.delete_voucher(admin, cp1.id, reason="Entered in error")
        cp2 = vouchers.create_voucher(
            admin,
            category="CP",
            voucher_date="2026-12-28",
            payee_or_source="Next Payee",
            amount_paise=100000,
        )
        assert cp2.voucher_number == "CP/002"
        assert any(e.action == "voucher_deleted" and "CP/001" in (e.details or "") for e in audit.list_audit_logs(admin))

        # Linked BP voucher cannot be deleted.
        chq = cheques.create_cheque(
            admin,
            cheque_number="000801",
            cheque_date="2026-12-28",
            payee_name="Vendor",
            amount_paise=500000,
            cheque_category="other",
        )
        bp = vouchers.create_voucher(
            admin,
            category="BP",
            voucher_date="2026-12-28",
            payee_or_source="Vendor",
            amount_paise=500000,
            cheque_id=chq.id,
        )
        with pytest.raises(VoucherError, match="Cancel Voucher"):
            vouchers.delete_voucher(admin, bp.id, reason="Try delete linked")
    finally:
        db.dispose()


def test_phase8_reports_analytics_dedup_and_exports(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, _t, _p, _c, _pr, donations, cheques, vouchers, reports, admin = _make_env(tmp_path)
    try:
        # Active Tamil donation + voided donation
        donations.create_donation(
            admin,
            donor_name="பிரசன்னா குமார்",
            donation_date="2026-05-10",
            amount_paise=1000000,
            payment_method="upi",
        )
        d_void = donations.create_donation(
            admin,
            donor_name="Void Donor",
            donation_date="2026-05-11",
            amount_paise=500000,
            payment_method="cash",
        )
        donations.void_donation(admin, d_void.id, reason="Error")

        # Cheque linked to BP voucher (should NOT double-count!) + unlinked cheque
        c_linked = cheques.create_cheque(
            admin,
            cheque_number="000301",
            cheque_date="2026-05-12",
            payee_name="College A",
            amount_paise=2000000,
            cheque_category="institution",
            bank_name="Indian Bank",
        )
        vouchers.create_voucher(
            admin,
            category="BP",
            voucher_date="2026-05-12",
            payee_or_source="College A",
            amount_paise=2000000,
            cheque_id=c_linked.id,
        )
        cheques.create_cheque(
            admin,
            cheque_number="000302",
            cheque_date="2026-05-13",
            payee_name="Self",
            amount_paise=500000,
            cheque_category="self",
            bank_name="Indian Bank",
        )
        vouchers.create_voucher(
            admin,
            category="CP",
            voucher_date="2026-05-14",
            payee_or_source="Office",
            amount_paise=100000,
        )

        snap = reports.get_analytics(admin)
        assert snap.total_donations_count == 1
        assert snap.total_donations_paise == 1000000
        assert snap.voided_donations_count == 1
        # Deduplicated bank payments: 20,000 (BP linked to c_linked) + 5,000 (unlinked c2) = 25,000
        assert snap.unique_bank_payments_paise == 2500000

        # Verify all 10 reports execute cleanly.
        for key, _lbl in REPORT_TYPES:
            res = reports.run_report(admin, key, ReportFilters(financial_year="2026-27"))
            assert res.columns

        # Export Donation Register to CSV (UTF-8 BOM) & Excel (.xlsx) preserving Tamil text
        don_rep = reports.run_report(admin, "donation_register", ReportFilters(financial_year="2026-27"))
        assert don_rep.record_count == 1
        csv_out = reports.export_to_csv(admin, don_rep, tmp_path / "donations.csv")
        csv_text = csv_out.read_text(encoding="utf-8-sig")
        assert "பிரசன்னா குமார்" in csv_text
        assert "Void Donor" not in csv_text

        xlsx_out = reports.export_to_excel(admin, don_rep, tmp_path / "donations.xlsx")
        assert xlsx_out.is_file()
        wb = load_workbook(xlsx_out)
        ws = wb.active
        assert ws is not None
        assert ws.cell(row=2, column=2).value == "பிரசன்னா குமார்"

        # Cancelled & Voided report includes the voided donation.
        cv_rep = reports.run_report(admin, "cancelled_voided")
        assert cv_rep.record_count == 1
        assert cv_rep.rows[0][0] == "Donation"
    finally:
        db.dispose()


def test_phase8_main_window_reports_smoke(qapp: QApplication, tmp_path: Path) -> None:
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
        _admin,
    ) = _make_env(tmp_path)
    try:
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
            on_lock_requested=lambda: None,
            on_logout_requested=lambda: None,
        )
        win.select_module("reports")
        assert win.reports_page is not None
        assert win.reports_page.report_combo.count() == len(REPORT_TYPES)
        win.close()
    finally:
        db.dispose()
