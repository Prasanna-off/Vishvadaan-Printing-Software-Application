"""Phase 5 tests: Part A corrections + Donations module (CRUD, amount words, CSV, statements, UI)."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QWheelEvent
from PySide6.QtWidgets import QApplication, QComboBox, QDoubleSpinBox, QSpinBox

from app.core.permissions import ROLE_GUEST, PermissionDeniedError
from app.domain.amount_words import amount_to_words, format_paise_indian, paise_to_words, rupees_to_paise
from app.domain.templates import (
    KNOWN_STATIONERY_DIMENSIONS_MM,
    is_category_compatible_with_template,
)
from app.services.calibration_service import CalibrationService
from app.services.donation_service import (
    DEFAULT_DONATION_PURPOSE,
    DonationError,
    DonationService,
    build_receipt_field_data,
    guess_column_mapping,
    load_csv_preview,
)
from app.services.print_service import PrintSafetyError, PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.template_service import TemplateService
from app.ui.main_window import MainWindow
from app.ui.wheel_guard import WheelGuardEventFilter
from main import bootstrap_application, build_phase2_services


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_phase5_env(tmp_path: Path):
    config, db, app_service = bootstrap_application(base_dir=tmp_path)
    audit, auth, settings, backup, session = build_phase2_services(config, db)
    templates = TemplateService(config, db, audit)
    profiles = PrinterProfileService(db, audit)
    calibration = CalibrationService(db, profiles, audit)
    printing = PrintService(db, audit)
    donations = DonationService(db, audit)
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
        admin,
    )


def test_indian_amount_to_words_and_paise() -> None:
    assert amount_to_words("0") == "Rupees Zero Only"
    assert amount_to_words("1000") == "Rupees One Thousand Only"
    assert amount_to_words("12500") == "Rupees Twelve Thousand Five Hundred Only"
    assert amount_to_words("125000") == "Rupees One Lakh Twenty Five Thousand Only"
    assert amount_to_words("10000000") == "Rupees One Crore Only"
    assert paise_to_words(10050) == "Rupees One Hundred and Paise Fifty Only"
    assert paise_to_words(50) == "Paise Fifty Only"
    assert format_paise_indian(12500000) == "₹1,25,000.00"
    assert rupees_to_paise("₹1,250.75") == 125075
    with pytest.raises(ValueError):
        amount_to_words("-500")
    with pytest.raises(ValueError):
        amount_to_words("abc")


def test_scan_rotation_persistence_and_independence(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, templates, _p, _c, _pr, _d, admin = _make_phase5_env(tmp_path)
    try:
        src = tmp_path / "dr_scan.png"
        Image.new("RGB", (200, 120), color=(255, 255, 255)).save(src, format="PNG")
        stored = templates.store_reference_scan(admin, src)

        for angle in (0, 90, 180, 270):
            t = templates.create_template(
                admin,
                template_name=f"DR Rot {angle}",
                template_type="donation_receipt",
                width_mm=171.0,
                height_mm=130.0,
                orientation="landscape",
                reference_image_path=str(stored),
                scan_rotation_deg=angle,
            )
            reloaded = templates.get_template(admin, t.id)  # type: ignore[arg-type]
            assert reloaded.scan_rotation_deg == angle
            assert reloaded.width_mm == pytest.approx(171.0)
            assert reloaded.height_mm == pytest.approx(130.0)
    finally:
        db.dispose()


def test_wheel_guard_blocks_spinbox_and_combobox_changes(qapp: QApplication) -> None:
    filt = WheelGuardEventFilter(qapp)
    qapp.installEventFilter(filt)
    try:
        spin = QSpinBox()
        spin.setRange(0, 100)
        spin.setValue(10)

        dspin = QDoubleSpinBox()
        dspin.setRange(0.0, 500.0)
        dspin.setValue(171.0)

        combo = QComboBox()
        combo.addItems(["Donation Receipt", "Shared Voucher", "Cheque Front"])
        combo.setCurrentIndex(0)

        wheel_evt = QWheelEvent(
            QPointF(5, 5),
            QPointF(5, 5),
            QPoint(0, 0),
            QPoint(0, 120),
            Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase,
            False,
        )
        for widget in (spin, dspin, combo):
            QApplication.sendEvent(widget, wheel_evt)

        assert spin.value() == 10
        assert dspin.value() == pytest.approx(171.0)
        assert combo.currentIndex() == 0
    finally:
        qapp.removeEventFilter(filt)


def test_category_template_compatibility_and_calibration_dimensions(tmp_path: Path) -> None:
    assert KNOWN_STATIONERY_DIMENSIONS_MM["donation_receipt"] == (171.0, 130.0)
    assert KNOWN_STATIONERY_DIMENSIONS_MM["payment_voucher"] == (190.0, 126.0)
    assert KNOWN_STATIONERY_DIMENSIONS_MM["cheque_front"] == (213.5, 94.0)
    assert KNOWN_STATIONERY_DIMENSIONS_MM["cheque_back"] == (213.5, 94.0)

    assert is_category_compatible_with_template("DR", "donation_receipt") is True
    assert is_category_compatible_with_template("DR", "payment_voucher") is False
    assert is_category_compatible_with_template("CP", "payment_voucher") is True
    assert is_category_compatible_with_template("BP", "payment_voucher") is True
    assert is_category_compatible_with_template("cheque_front", "cheque_front") is True
    assert is_category_compatible_with_template("cheque_back", "cheque_front") is False

    _cfg, db, _app, _audit, _auth, _s, _b, _sess, templates, _p, _c, printing, _d, admin = _make_phase5_env(tmp_path)
    try:
        pv = templates.create_template(
            admin,
            template_name="Shared Voucher",
            template_type="payment_voucher",
            width_mm=190.0,
            height_mm=126.0,
            orientation="landscape",
        )
        templates.approve_template(admin, pv.id)  # type: ignore[arg-type]
        pv_active = templates.activate_template(admin, pv.id)  # type: ignore[arg-type]

        with pytest.raises(PrintSafetyError):
            printing.validate_production_print(admin, pv_active, document_category="DR")
    finally:
        db.dispose()


def test_donation_crud_void_search_statement_receipt_mapping_and_rbac(tmp_path: Path) -> None:
    _cfg, db, _app, audit, auth, _s, _b, _sess, _t, _p, _c, _pr, donations, admin = _make_phase5_env(tmp_path)
    try:
        today = date.today().isoformat()
        d1 = donations.create_donation(
            admin,
            donor_name="Sri Lakshmi Trust",
            donation_date=today,
            amount_paise=12500000,  # ₹1,25,000.00
            payment_method="upi",
            payment_reference="UTR123456",
        )
        assert d1.purpose == DEFAULT_DONATION_PURPOSE
        assert d1.payment_method == "upi"
        assert d1.amount_words == "Rupees One Lakh Twenty Five Thousand Only"

        # Receipt mapping MUST NOT generate/print a replacement serial number.
        mapped = build_receipt_field_data(d1)
        assert "receipt_number" not in mapped
        assert mapped["donor_name"] == "Sri Lakshmi Trust"
        assert mapped["cheque_number"] == "UTR123456"
        assert mapped["amount_digits"] == "1,25,000.00"

        # Edit donation.
        d1_edit = donations.update_donation(
            admin,
            d1.id,
            donor_name="Sri Lakshmi Trust",
            donation_date=today,
            amount_paise=12500000,
            payment_method="neft",
            payment_reference="NEFT999",
            bank_name="Indian Bank",
            purpose="Education Scholarship Fund",
        )
        assert d1_edit.payment_method == "neft"
        assert d1_edit.purpose == "Education Scholarship Fund"

        # Search, dashboard, and donor statement.
        assert len(donations.search_donations(admin, query="lakshmi")) == 1
        assert len(donations.search_donations(admin, payment_method="neft")) == 1
        assert len(donations.search_donations(admin, payment_method="cash")) == 0
        stats = donations.get_dashboard_stats(admin)
        assert stats.total_count == 1
        assert stats.total_amount_paise == 12500000
        stmt = donations.get_donor_statement(admin, donor_name="Lakshmi")
        assert stmt.total_amount_paise == 12500000

        # Void preserves record and requires reason.
        with pytest.raises(DonationError):
            donations.void_donation(admin, d1.id, reason="   ")
        voided = donations.void_donation(admin, d1.id, reason="Entered in error")
        assert voided.status == "voided"
        assert donations.get_dashboard_stats(admin).total_count == 0

        # Guest is read-only.
        auth.create_user(admin, username="guest2", display_name="Guest", password="GuestPassword!1", role=ROLE_GUEST)
        guest = auth.authenticate("guest2", "GuestPassword!1")
        assert len(donations.search_donations(guest)) == 1
        with pytest.raises(PermissionDeniedError):
            donations.create_donation(
                guest,
                donor_name="Blocked",
                donation_date=today,
                amount_paise=10000,
                payment_method="cash",
            )

        actions = {e.action for e in audit.list_audit_logs(admin)}
        assert {"donation_created", "donation_updated", "donation_voided"} <= actions
    finally:
        db.dispose()


def test_csv_import_tamil_encoding_duplicates_and_invalid_rows(tmp_path: Path) -> None:
    _cfg, db, _app, audit, _auth, _s, _b, _sess, _t, _p, _c, _pr, donations, admin = _make_phase5_env(tmp_path)
    try:
        csv_file = tmp_path / "sms_export.csv"
        csv_file.write_text(
            "Donor,Txn Date,Amt,Mode,Ref No,SMS ID\n"
            "பிரசன்னா குமார்,01-04-2026,\"1,500.00\",UPI,UPI001,S1\n"
            "Ramesh,02-04-2026,bad_amount,Cash,,S2\n"
            "பிரசன்னா குமார்,01-04-2026,1500.00,UPI,UPI001,S1\n",
            encoding="utf-8-sig",
        )
        preview = load_csv_preview(csv_file)
        assert preview.total_rows == 3
        mapping = guess_column_mapping(preview.headers)
        staged = donations.stage_csv_rows(admin, preview, mapping)
        assert [r.status for r in staged] == ["valid", "invalid", "duplicate"]

        batch = donations.commit_csv_import(admin, preview, mapping, staged, include_duplicates=False)
        assert batch.accepted_rows == 1
        assert batch.rejected_rows == 1
        assert batch.duplicate_rows == 1

        # Re-importing the same file flags row 1 as duplicate safely.
        staged_again = donations.stage_csv_rows(admin, preview, mapping)
        assert staged_again[0].status == "duplicate"

        found = donations.search_donations(admin, query="பிரசன்னா")
        assert len(found) == 1
        assert found[0].amount_paise == 150000
        assert len(donations.list_import_history(admin)) == 1
        assert any(e.action == "donations_csv_imported" for e in audit.list_audit_logs(admin))
    finally:
        db.dispose()


def test_main_window_donations_and_calibration_dims_smoke(qapp: QApplication, tmp_path: Path) -> None:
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
        _admin,
    ) = _make_phase5_env(tmp_path)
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
            on_lock_requested=lambda: None,
            on_logout_requested=lambda: None,
        )
        win.select_module("donations")
        assert win.donations_page is not None
        assert win.donations_page.tabs.count() == 4

        # Verify Printing & Calibration empty printer state and DR calibration dimensions.
        win.select_module("printing")
        assert win.printing_page is not None
        assert not win.printing_page.profiles_empty_banner.isHidden()
        assert not win.printing_page.prod_print_btn.isEnabled()

        dr_idx = win.printing_page.cal_type_combo.findData("donation_receipt")
        win.printing_page.cal_type_combo.setCurrentIndex(dr_idx)
        assert win.printing_page.cal_w_spin.value() == pytest.approx(171.0)
        assert win.printing_page.cal_h_spin.value() == pytest.approx(130.0)

        chq_idx = win.printing_page.cal_type_combo.findData("cheque_front")
        win.printing_page.cal_type_combo.setCurrentIndex(chq_idx)
        assert win.printing_page.cal_w_spin.value() == pytest.approx(213.5)
        assert win.printing_page.cal_h_spin.value() == pytest.approx(94.0)
        win.close()
    finally:
        db.dispose()
