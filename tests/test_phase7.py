"""Tests for Phase 6.1 (Cheque Front Mapping & Delete) and Phase 7 (CP/BP Vouchers)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.core.permissions import ROLE_GUEST, ROLE_STAFF, PermissionDeniedError
from app.services.calibration_service import CalibrationService
from app.services.cheque_service import (
    ChequeError,
    ChequeService,
    build_cheque_front_field_data,
)
from app.services.donation_service import DonationService
from app.services.print_service import PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.template_service import TemplateService
from app.services.voucher_service import (
    VoucherError,
    VoucherService,
    build_voucher_field_data,
    compute_financial_year,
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
        admin,
    )


def test_phase6_1_cheque_front_mapping_and_safe_deletion(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, _s, _b, _sess, _t, _p, _c, _pr, _d, cheques, vouchers, admin = _make_env(tmp_path)
    try:
        chq = cheques.create_cheque(
            admin,
            cheque_number="000901",
            cheque_date="2026-12-28",
            payee_name="Vishvadaan Educational Charitable Trust",
            amount_paise=1500000,
            cheque_category="institution",
            bank_name="",
        )
        front = build_cheque_front_field_data(chq)
        assert front["payee"] == "Vishvadaan Educational Charitable"
        assert front["payee_copy"] == "Trust"
        assert front["date"] == "28-12-2026"
        assert front["amount_digits"] == "15,000.00"
        assert front["amount_words"] == "Rupees Fifteen Thousand Only"
        assert front["cheque_number"] == "000901"
        assert front["bank_name"] == ""  # missing optional field stays blank
        assert front["crossing_mark"] == "A/C PAYEE ONLY"

        # Non-admin cannot delete.
        auth.create_user(admin, username="staff9", display_name="Staff", password="StaffPassword!1", role=ROLE_STAFF)
        staff = auth.authenticate("staff9", "StaffPassword!1")
        with pytest.raises(PermissionDeniedError):
            cheques.delete_cheque(staff, chq.id, reason="Unauthorized")

        # Missing reason blocked.
        with pytest.raises(ChequeError):
            cheques.delete_cheque(admin, chq.id, reason="  ")

        # Eligible draft cheque can be deleted and leaves audit snapshot.
        info = cheques.delete_cheque(admin, chq.id, reason="Draft created in error")
        assert info["cheque_number"] == "000901"
        assert any(e.action == "cheque_deleted" and "000901" in (e.details or "") for e in audit.list_audit_logs(admin))

        # Printed cheque cannot be deleted.
        chq2 = cheques.create_cheque(
            admin,
            cheque_number="000902",
            cheque_date="2026-12-28",
            payee_name="Self",
            amount_paise=200000,
            cheque_category="self",
        )
        cheques.mark_cheque_printed(admin, chq2.id, side="front")
        with pytest.raises(ChequeError, match="Cancel Cheque"):
            cheques.delete_cheque(admin, chq2.id, reason="Try delete printed")

        # Linked cheque cannot be deleted.
        chq3 = cheques.create_cheque(
            admin,
            cheque_number="000903",
            cheque_date="2026-12-28",
            payee_name="Vendor",
            amount_paise=300000,
            cheque_category="other",
        )
        vouchers.create_voucher(
            admin,
            category="BP",
            voucher_date="2026-12-28",
            payee_or_source="Vendor",
            amount_paise=300000,
            payment_mode="cheque",
            cheque_id=chq3.id,
        )
        with pytest.raises(ChequeError, match="Cancel Cheque"):
            cheques.delete_cheque(admin, chq3.id, reason="Try delete linked")
    finally:
        db.dispose()


def test_phase7_vouchers_numbering_cheque_linking_and_rbac(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, _s, _b, _sess, _t, _p, _c, _pr, _d, cheques, vouchers, admin = _make_env(tmp_path)
    try:
        assert compute_financial_year("2026-04-01") == "2026-27"
        assert compute_financial_year("2026-03-31") == "2025-26"

        # CP sequence allocation
        cp1 = vouchers.create_voucher(
            admin,
            category="CP",
            voucher_date="2026-04-10",
            payee_or_source="Stationery Shop",
            amount_paise=125000,
            purpose="Office Stationery",
        )
        cp2 = vouchers.create_voucher(
            admin,
            category="CP",
            voucher_date="2026-04-12",
            payee_or_source="Post Office",
            amount_paise=50000,
            purpose="Postage",
        )
        assert cp1.voucher_number == "CP/001"
        assert cp2.voucher_number == "CP/002"
        assert cp1.heading_text == "CASH PAYMENT VOUCHER"

        mapped_cp = build_voucher_field_data(cp1)
        assert mapped_cp["voucher_heading"] == "CASH PAYMENT VOUCHER"
        assert mapped_cp["voucher_number"] == "CP/001"
        assert mapped_cp["amount_digits"] == "1,250.00"
        assert mapped_cp["amount_words"] == "Rupees One Thousand Two Hundred Fifty Only"

        # BP linked to cheque
        chq = cheques.create_cheque(
            admin,
            cheque_number="000701",
            cheque_date="2026-05-01",
            payee_name="Landlord",
            amount_paise=2000000,
            cheque_category="rent",
        )
        bp1 = vouchers.create_voucher(
            admin,
            category="BP",
            voucher_date="2026-05-01",
            payee_or_source="Landlord",
            amount_paise=2000000,
            payment_mode="cheque",
            cheque_id=chq.id,
        )
        assert bp1.voucher_number == "BP/001"
        assert bp1.heading_text == "BANK PAYMENT VOUCHER"
        assert cheques.get_cheque(admin, chq.id).voucher_ref == "BP/001"
        # Creating BP does NOT auto-mark cheque as printed/issued.
        assert cheques.get_cheque(admin, chq.id).lifecycle_status == "draft"

        # Duplicate linking blocked.
        with pytest.raises(VoucherError, match="already linked"):
            vouchers.create_voucher(
                admin,
                category="BP",
                voucher_date="2026-05-02",
                payee_or_source="Landlord",
                amount_paise=2000000,
                payment_mode="cheque",
                cheque_id=chq.id,
            )

        # CP cannot link to cheque.
        with pytest.raises(VoucherError):
            vouchers.create_voucher(
                admin,
                category="CP",
                voucher_date="2026-05-02",
                payee_or_source="Someone",
                amount_paise=10000,
                cheque_id=chq.id,
            )

        # Cancel requires reason and unlinks voucher_ref from cheque.
        with pytest.raises(VoucherError):
            vouchers.cancel_voucher(admin, bp1.id, reason=" ")
        cancelled = vouchers.cancel_voucher(admin, bp1.id, reason="Cheque replaced")
        assert cancelled.status == "voided"
        assert cheques.get_cheque(admin, chq.id).voucher_ref == ""

        # Guest is read-only.
        auth.create_user(admin, username="guest7", display_name="Guest", password="GuestPassword!1", role=ROLE_GUEST)
        guest = auth.authenticate("guest7", "GuestPassword!1")
        assert len(vouchers.search_vouchers(guest)) == 3
        with pytest.raises(PermissionDeniedError):
            vouchers.create_voucher(
                guest,
                category="CP",
                voucher_date="2026-05-03",
                payee_or_source="Blocked",
                amount_paise=1000,
            )

        actions = {e.action for e in audit.list_audit_logs(admin)}
        assert {"voucher_created", "voucher_cancelled"} <= actions
    finally:
        db.dispose()


def test_phase7_main_window_vouchers_smoke(qapp: QApplication, tmp_path: Path) -> None:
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
            on_lock_requested=lambda: None,
            on_logout_requested=lambda: None,
        )
        win.select_module("vouchers")
        assert win.vouchers_page is not None
        assert win.vouchers_page.tabs.count() == 2
        win.close()
    finally:
        db.dispose()
