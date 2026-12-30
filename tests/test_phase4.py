"""Phase 3 corrections + Phase 4 tests: rotation, delete, stationery formats, print engine & calibration."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import QApplication

from app.core.permissions import ROLE_GUEST, PermissionDeniedError
from app.domain.templates import (
    STATIONERY_TYPES,
    TemplateFieldSpec,
    detect_boundary_warnings,
    effective_bounds_mm,
    mm_to_device_units,
    mm_to_points,
    normalize_rotation,
)
from app.infrastructure.printing.physical_renderer import (
    configure_printer_for_stationery,
    render_calibration_pdf,
    render_template_to_painter,
    render_template_to_pdf,
    resolve_field_value,
)
from app.services.calibration_service import CalibrationService
from app.services.print_service import PrintSafetyError, PrintService
from app.services.printer_profile_service import PrinterProfileError, PrinterProfileService
from app.services.template_service import TemplateError, TemplateService
from app.ui.main_window import MainWindow
from main import bootstrap_application, build_phase2_services


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_phase4_env(tmp_path: Path):
    config, db, app_service = bootstrap_application(base_dir=tmp_path)
    audit, auth, settings, backup, session = build_phase2_services(config, db)
    templates = TemplateService(config, db, audit)
    profiles = PrinterProfileService(db, audit)
    calibration = CalibrationService(db, profiles, audit)
    printing = PrintService(db, audit)
    admin = auth.create_initial_admin(
        username="admin", display_name="Admin", password="AdminPassword!1"
    )
    session.start_session(admin)
    return config, db, app_service, audit, auth, settings, backup, session, templates, profiles, calibration, printing, admin


def test_mm_conversions_to_points_and_device_units() -> None:
    assert mm_to_points(25.4) == pytest.approx(72.0)
    assert mm_to_points(190.0) == pytest.approx(190.0 * 72.0 / 25.4)
    assert mm_to_device_units(25.4, 300.0) == pytest.approx(300.0)
    assert mm_to_device_units(25.4, 600.0) == pytest.approx(600.0)
    with pytest.raises(ValueError):
        mm_to_device_units(10.0, 0.0)


def test_corrected_stationery_formats_and_no_separate_receipt_voucher(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, templates, _p, _c, _pr, admin = _make_phase4_env(tmp_path)
    try:
        codes = [code for code, _ in STATIONERY_TYPES]
        assert codes == ["donation_receipt", "payment_voucher", "cheque_front", "cheque_back"]
        assert "receipt_voucher" not in codes

        with pytest.raises(TemplateError):
            templates.create_template(
                admin,
                template_name="Invalid Separate Receipt Voucher",
                template_type="receipt_voucher",
                width_mm=190.0,
                height_mm=126.0,
                orientation="landscape",
            )
    finally:
        db.dispose()


def test_rotation_persistence_bounds_and_rendering(qapp: QApplication, tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, templates, _p, _c, _pr, admin = _make_phase4_env(tmp_path)
    try:
        for angle in (0, 90, 180, 270):
            assert normalize_rotation(angle) == angle
        with pytest.raises(ValueError):
            normalize_rotation(45)

        t = templates.create_template(
            admin,
            template_name="Rotation Test",
            template_type="payment_voucher",
            width_mm=190.0,
            height_mm=126.0,
            orientation="landscape",
            fields=[
                TemplateFieldSpec(f"f_{ang}", f"Angle {ang}", 20.0 + ang / 4.0, 30.0, 30.0, 8.0, rotation_deg=ang)
                for ang in (0, 90, 180, 270)
            ],
        )
        reloaded = templates.get_template(admin, t.id)  # type: ignore[arg-type]
        assert [f.rotation_deg for f in reloaded.fields] == [0, 90, 180, 270]

        # Rotated field near top edge should trigger boundary warning when 90 deg swaps effective H/W.
        rot_edge = TemplateFieldSpec("edge", "Edge", x_mm=10.0, y_mm=2.0, width_mm=40.0, height_mm=8.0, rotation_deg=90)
        bx, by, bw, bh = effective_bounds_mm(rot_edge)
        assert bw == pytest.approx(8.0)
        assert bh == pytest.approx(40.0)
        assert len(detect_boundary_warnings(190.0, 126.0, [rot_edge])) == 1

        # Render to image cleanly at all 4 angles.
        img = QImage(400, 300, QImage.Format.Format_ARGB32)
        painter = QPainter(img)
        render_template_to_painter(painter, reloaded, {}, dpi_x=96.0, dpi_y=96.0, is_test_print=True)
        painter.end()
    finally:
        db.dispose()


def test_template_safe_delete_orphan_scan_and_history_protection(tmp_path: Path) -> None:
    config, db, _app, audit, auth, _s, _b, _sess, templates, _p, _c, printing, admin = _make_phase4_env(tmp_path)
    try:
        # Upload scan and create draft template.
        scan_src = tmp_path / "scan.png"
        Image.new("RGB", (100, 60), color=(255, 255, 255)).save(scan_src, format="PNG")
        stored_scan = templates.store_reference_scan(admin, scan_src)

        draft = templates.create_template(
            admin,
            template_name="Draft To Delete",
            template_type="donation_receipt",
            width_mm=171.0,
            height_mm=130.0,
            orientation="landscape",
            reference_image_path=str(stored_scan),
        )
        assert draft.id is not None

        # Guest cannot delete.
        auth.create_user(admin, username="guest1", display_name="Guest", password="GuestPassword!1", role=ROLE_GUEST)
        guest = auth.authenticate("guest1", "GuestPassword!1")
        with pytest.raises(PermissionDeniedError):
            templates.delete_template(guest, draft.id)

        # Duplicate shares same scan file; deleting draft must preserve scan for duplicate!
        dup = templates.duplicate_template(admin, draft.id, new_name="Kept Copy")
        templates.delete_template(admin, draft.id)
        assert stored_scan.is_file()

        # Approve & activate dup -> cannot delete active template.
        templates.approve_template(admin, dup.id)  # type: ignore[arg-type]
        templates.activate_template(admin, dup.id)  # type: ignore[arg-type]
        with pytest.raises(TemplateError):
            templates.delete_template(admin, dup.id)  # type: ignore[arg-type]

        # Deactivate, record print history -> still cannot physically delete (must archive).
        templates.deactivate_template(admin, dup.id)  # type: ignore[arg-type]
        printing.record_print_job(
            admin,
            document_type="donation_receipt",
            document_id=0,
            document_category="DR",
            template=dup,
            printer_profile_id=None,
            printer_name="TestPDF",
            print_mode="test",
        )
        with pytest.raises(TemplateError):
            templates.delete_template(admin, dup.id)  # type: ignore[arg-type]

        # Unreferenced scan cleanup when deleting the sole template using it.
        scan2_src = tmp_path / "scan2.png"
        Image.new("RGB", (80, 50), color=(255, 255, 255)).save(scan2_src, format="PNG")
        stored_scan2 = templates.store_reference_scan(admin, scan2_src)
        solo = templates.create_template(
            admin,
            template_name="Solo Draft",
            template_type="cheque_front",
            width_mm=213.5,
            height_mm=94.0,
            orientation="landscape",
            reference_image_path=str(stored_scan2),
        )
        templates.delete_template(admin, solo.id)  # type: ignore[arg-type]
        assert not stored_scan2.exists()

        actions = {e.action for e in audit.list_audit_logs(admin)}
        assert "template_deleted" in actions
    finally:
        db.dispose()


def test_shared_voucher_headings_and_conditional_visibility() -> None:
    heading = TemplateFieldSpec("voucher_heading", "Heading", 10, 10, 60, 8)
    cp_only = TemplateFieldSpec("cash_note", "Cash Note", 10, 20, 40, 7, visibility_condition="cp_only")
    bp_only = TemplateFieldSpec("bank_note", "Bank Note", 10, 20, 40, 7, visibility_condition="bp_only")
    crossing = TemplateFieldSpec("crossing_mark", "Crossing", 10, 5, 30, 6, visibility_condition="crossing_enabled")

    assert resolve_field_value(heading, {}, {"document_category": "CP"}) == "CASH PAYMENT VOUCHER"
    assert resolve_field_value(heading, {}, {"document_category": "BP"}) == "BANK PAYMENT VOUCHER"
    assert resolve_field_value(heading, {}, {"document_category": "BR"}) == "RECEIPT VOUCHER"

    assert cp_only.is_visible_for_context({"document_category": "CP"}) is True
    assert cp_only.is_visible_for_context({"document_category": "BP"}) is False
    assert bp_only.is_visible_for_context({"document_category": "BP"}) is True
    assert crossing.is_visible_for_context({"crossing_enabled": True}) is True
    assert crossing.is_visible_for_context({"crossing_enabled": False}) is False


def test_printer_profiles_offsets_calibration_and_cheque_front_back_independence(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, _t, profiles, calibration, printing, admin = _make_phase4_env(tmp_path)
    try:
        prof = profiles.create_profile(
            admin,
            profile_name="Office Laser",
            printer_name="TestLaserPrinter",
            x_offset_mm=1.5,
            y_offset_mm=-0.5,
            custom_paper_supported=True,
            set_default=True,
        )
        assert prof.is_default is True

        # Independent offsets for cheque_front and cheque_back.
        calibration.apply_correction(
            admin,
            printer_profile_id=prof.id,
            template_type="cheque_front",
            measured_x_mm=2.0,
            measured_y_mm=1.0,
            scope="template",
        )
        calibration.apply_correction(
            admin,
            printer_profile_id=prof.id,
            template_type="cheque_back",
            measured_x_mm=-1.0,
            measured_y_mm=3.0,
            scope="template",
        )

        assert profiles.compute_total_offset(prof.id, "cheque_front") == pytest.approx((3.5, 0.5))
        assert profiles.compute_total_offset(prof.id, "cheque_back") == pytest.approx((0.5, 2.5))

        # Global adjustment shifts both equally.
        calibration.apply_correction(
            admin,
            printer_profile_id=prof.id,
            template_type="cheque_front",
            measured_x_mm=0.5,
            measured_y_mm=0.5,
            scope="global",
        )
        assert profiles.compute_total_offset(prof.id, "cheque_front") == pytest.approx((4.0, 1.0))
        assert profiles.compute_total_offset(prof.id, "cheque_back") == pytest.approx((1.0, 3.0))

        # Explicit calibration approval.
        calibration.approve_calibration(admin, printer_profile_id=prof.id, template_type="cheque_front")
        assert profiles.get_template_offset(prof.id, "cheque_front").calibration_status == "approved"
        assert profiles.get_template_offset(prof.id, "cheque_back").calibration_status != "approved"
        assert len(calibration.list_history(admin)) == 4

        # Cannot delete printer profile referenced by print history.
        printing.record_print_job(
            admin,
            document_type="cheque_front",
            document_id=0,
            document_category="cheque_front",
            template=None,
            printer_profile_id=prof.id,
            printer_name=prof.printer_name,
            print_mode="test",
        )
        with pytest.raises(PrinterProfileError):
            profiles.delete_profile(admin, prof.id)
    finally:
        db.dispose()


def test_production_print_blocked_for_draft_and_pdf_custom_size(qapp: QApplication, tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _s, _b, _sess, templates, _p, _c, printing, admin = _make_phase4_env(tmp_path)
    try:
        draft = templates.create_template(
            admin,
            template_name="Voucher Draft",
            template_type="payment_voucher",
            width_mm=190.0,
            height_mm=126.0,
            orientation="landscape",
            fields=[TemplateFieldSpec("voucher_heading", "Heading", 20.0, 12.0, 80.0, 8.0)],
        )
        # Production print strictly blocked for draft.
        with pytest.raises(PrintSafetyError):
            printing.validate_production_print(admin, draft)

        # Approved but NOT active -> still blocked.
        approved = templates.approve_template(admin, draft.id)  # type: ignore[arg-type]
        with pytest.raises(PrintSafetyError):
            printing.validate_production_print(admin, approved)

        # Approved AND active -> allowed, but reprint requires explicit reason.
        active = templates.activate_template(admin, draft.id)  # type: ignore[arg-type]
        printing.validate_production_print(admin, active)
        with pytest.raises(PrintSafetyError):
            printing.validate_production_print(admin, active, is_reprint=True, reprint_reason="")
        printing.validate_production_print(admin, active, is_reprint=True, reprint_reason="Paper jam")

        # Test print never consumes financial document numbers (document_id forced to 0).
        job = printing.record_print_job(
            admin,
            document_type="payment_voucher",
            document_id=999,
            document_category="CP",
            template=active,
            printer_profile_id=None,
            printer_name="PDF",
            print_mode="test",
        )
        assert job.document_id == 0

        # Custom PDF generation (exact mm dimensions, no A4 fallback).
        cal_pdf = tmp_path / "cal_190x126.pdf"
        setup = render_calibration_pdf(
            cal_pdf, width_mm=190.0, height_mm=126.0, orientation="landscape"
        )
        assert cal_pdf.is_file() and cal_pdf.stat().st_size > 0
        assert setup.custom_size_supported is True

        tpl_pdf = tmp_path / "tpl_190x126.pdf"
        render_template_to_pdf(
            tpl_pdf, active, {}, context={"document_category": "BP"}, is_test_print=True
        )
        assert tpl_pdf.is_file() and tpl_pdf.stat().st_size > 0

        # Direct QPrinter configuration preserves 213.5 × 94 mm cheque size.
        qp = QPrinter(QPrinter.PrinterMode.HighResolution)
        qp.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
        qp.setOutputFileName(str(tmp_path / "cheque.pdf"))
        chq_setup = configure_printer_for_stationery(qp, width_mm=213.5, height_mm=94.0, orientation="landscape")
        assert chq_setup.custom_size_supported is True
    finally:
        db.dispose()


def test_main_window_printing_hub_smoke(qapp: QApplication, tmp_path: Path) -> None:
    _cfg, db, app_service, audit, auth, settings, backup, session, templates, profiles, calibration, printing, _admin = (
        _make_phase4_env(tmp_path)
    )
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
            on_lock_requested=lambda: None,
            on_logout_requested=lambda: None,
        )
        win.select_module("printing")
        assert win.printing_page is not None
        assert win.printing_page.tabs.count() == 5
        win.close()
    finally:
        db.dispose()
