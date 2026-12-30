"""Targeted tests for Bug Fix 01.2: Interactive A4 Positioning, Printing Behaviour & Branding."""

from __future__ import annotations

import hashlib
from pathlib import Path

from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QImage, QKeyEvent, QPainter
from PySide6.QtPrintSupport import QPrinter
from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.core.paths import resolve_app_paths
from app.domain.templates import PrintTemplateSpec, TemplateFieldSpec
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.infrastructure.printing.physical_renderer import (
    A4AlignmentSpec,
    configure_printer_for_a4_landscape,
    render_template_to_painter,
    render_template_to_pdf,
    validate_effective_printer_settings,
)
from app.services.app_service import AppService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.calibration_service import CalibrationService
from app.services.donation_service import DonationRecord, build_receipt_field_data
from app.services.print_service import PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.template_service import TemplateService
from app.services.voucher_service import VoucherRecord, build_voucher_field_data
from app.ui.main_window import MainWindow
from app.ui.printing_page import PrintingPage
from app.ui.settings_page import SettingsPage


def test_interactive_a4_positioning_tab_and_persistence(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    db = DatabaseManager(tmp_path / "pos.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")

    cfg = AppConfig.for_base_dir(tmp_path)
    ts = TemplateService(cfg, db, audit)
    pps = PrinterProfileService(db, audit)
    cal = CalibrationService(db, pps, audit)
    ps = PrintService(db, audit)

    p1 = pps.create_profile(admin, profile_name="Laser A", printer_name="HP Laser A", set_default=True)
    p2 = pps.create_profile(admin, profile_name="Laser B", printer_name="HP Laser B")

    page = PrintingPage(
        template_service=ts,
        profile_service=pps,
        calibration_service=cal,
        print_service=ps,
        get_current_user=lambda: admin,
    )
    try:
        page.refresh_all()
        assert page.tabs.tabText(page.tabs.count() - 1) == "Paper Positioning"
        assert page.pos_template_combo.count() == 4

        # Select Donation Receipt (171 x 130 mm -> max X = 126.0, max Y = 80.0)
        idx_dr = page.pos_template_combo.findData("donation_receipt")
        page.pos_template_combo.setCurrentIndex(idx_dr)
        assert page.pos_x_input.maximum() == 126.0
        assert page.pos_y_input.maximum() == 80.0
        assert page.pos_x_input.value() == 0.0
        assert page.pos_y_input.value() == 0.0

        # Slider -> spinbox & canvas sync
        page.pos_x_slider.setValue(255)  # 25.5 mm
        assert page.pos_x_input.value() == 25.5
        assert page.pos_canvas._stationery_item.get_mm_position()[0] == 25.5

        # Spinbox -> slider & canvas sync
        page.pos_y_input.setValue(14.3)
        assert page.pos_y_slider.value() == 143
        assert page.pos_canvas._stationery_item.get_mm_position()[1] == 14.3

        # Canvas drag/move -> slider & spinbox sync without modifying template field coords
        dr_tpl = page._selected_positioning_template()[1]
        orig_fields = [(f.x_mm, f.y_mm, f.width_mm, f.height_mm) for f in dr_tpl.fields] if dr_tpl else []

        page.pos_canvas._stationery_item.set_mm_position(40.2, 22.8, notify=True)
        assert page.pos_x_input.value() == 40.2
        assert page.pos_y_input.value() == 22.8
        assert page.pos_x_slider.value() == 402
        assert page.pos_y_slider.value() == 228
        if dr_tpl:
            assert [(f.x_mm, f.y_mm, f.width_mm, f.height_mm) for f in dr_tpl.fields] == orig_fields

        # Arrow key fine adjustment
        ev = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier)
        page.pos_canvas.keyPressEvent(ev)
        assert page.pos_x_input.value() == 40.3

        # Centre / Middle buttons
        page.pos_center_btn.click()
        page.pos_middle_btn.click()
        assert page.pos_x_input.value() == 63.0
        assert page.pos_y_input.value() == 40.0

        # Save Position for Printer A + Donation Receipt
        pps.save_a4_alignment(
            admin,
            printer_profile_id=p1.id,
            template_type="donation_receipt",
            alignment=A4AlignmentSpec(
                paper_mode="a4",
                h_align="left",
                v_align="top",
                margin_left_mm=40.3,
                margin_top_mm=22.8,
                orientation="landscape",
            ),
        )

        # Switch to Cheque Front (213.5 x 94 mm -> max X = 83.5, max Y = 116.0)
        idx_cf = page.pos_template_combo.findData("cheque_front")
        page.pos_template_combo.setCurrentIndex(idx_cf)
        assert page.pos_x_input.maximum() == 83.5
        assert page.pos_y_input.maximum() == 116.0
        assert page.pos_x_input.value() == 0.0

        # Switch to Printer B + Donation Receipt -> should be 0, 0
        page.pos_printer_combo.setCurrentIndex(page.pos_printer_combo.findData(p2.id))
        page.pos_template_combo.setCurrentIndex(idx_dr)
        assert page.pos_x_input.value() == 0.0
        assert page.pos_y_input.value() == 0.0

        # Switch back to Printer A + Donation Receipt -> restores 40.3, 22.8
        page.pos_printer_combo.setCurrentIndex(page.pos_printer_combo.findData(p1.id))
        assert page.pos_x_input.value() == 40.3
        assert page.pos_y_input.value() == 22.8

        # Reset button resets to 0, 0
        page.pos_reset_btn.click()
        assert page.pos_x_input.value() == 0.0
        assert page.pos_y_input.value() == 0.0
    finally:
        page.close()
        db.engine.dispose()


def test_a4_landscape_pdf_and_printer_validation(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(tmp_path / "dummy.pdf"))
    res = configure_printer_for_a4_landscape(printer, stationery_x_mm=10.0, stationery_y_mm=10.0, stationery_w_mm=171.0, stationery_h_mm=130.0)
    assert abs(res.reported_width_mm - 297.0) <= 3.0
    assert abs(res.reported_height_mm - 210.0) <= 3.0
    eff = validate_effective_printer_settings(printer)
    assert eff.custom_size_supported is True

    tpl = PrintTemplateSpec(
        id=1,
        template_type="cheque_front",
        template_name="ChequeFront",
        version_number=1,
        stationery_format="cheque",
        layout_side="front",
        width_mm=213.5,
        height_mm=94.0,
        orientation="landscape",
        status="approved",
        fields=[
            TemplateFieldSpec(
                field_key="crossing_mark",
                display_label="Crossing",
                x_mm=4.0,
                y_mm=4.0,
                width_mm=34.0,
                height_mm=7.0,
                font_size_pt=8.0,
                is_bold=True,
                visibility_condition="crossing_enabled",
            )
        ],
    )
    pdf_out = tmp_path / "cheque_a4.pdf"
    warnings = render_template_to_pdf(
        pdf_out,
        tpl,
        {"crossing_mark": "A/C PAYEE ONLY"},
        context={"document_category": "cheque_front", "crossing_enabled": True},
        a4_alignment=A4AlignmentSpec(paper_mode="a4", h_align="left", v_align="top", margin_left_mm=25.0, margin_top_mm=15.0, orientation="landscape"),
    )
    assert pdf_out.is_file()
    assert pdf_out.stat().st_size > 500
    assert warnings == []


def test_voucher_payment_mode_and_donor_wrapping_preserved() -> None:
    v = VoucherRecord(
        id=1,
        financial_year="2026-27",
        voucher_number="BP/001",
        category="BP",
        sequence_number=1,
        voucher_type="bank_payment",
        voucher_date="2026-12-29",
        payee_or_source="Test Payee",
        amount_paise=150000,
        payment_mode="cheque",
        payment_reference="REF99",
        cheque_id=10,
        cheque_number="000456",
        expense_head_id=None,
        expense_head_name="Office",
        purpose="Supplies",
        status="active",
        created_at="2026-12-29T00:00:00Z",
    )
    vdata = build_voucher_field_data(v)
    assert vdata["payment_mode"] == "Cheque"
    assert vdata["cheque_number"] == "000456"

    from app.domain.text_wrap import wrap_payee_name
    wrapped = wrap_payee_name("Sri Ramakrishna Mission Vidyalaya Charitable Trust")
    assert len(wrapped.line1) <= 33
    assert wrapped.line2 != ""


def test_branding_assets_and_ui_placement(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    assert hashlib.sha256(Path("Docs/logo.png").read_bytes()).hexdigest() == hashlib.sha256(
        Path("app/assets/logo.png").read_bytes()
    ).hexdigest()
    assert Path("app/assets/app_icon.ico").is_file()

    paths = resolve_app_paths(base_dir=tmp_path)
    cfg = AppConfig(paths=paths)
    db = DatabaseManager(paths.db_path)
    run_migrations(db.engine)
    service = AppService(cfg, db)
    try:
        win = MainWindow(service)
        assert hasattr(win, "brand_logo")
        assert not win.brand_logo.pixmap().isNull()
        win.close()

        from app.services.backup_service import BackupService
        from app.services.settings_service import SettingsService
        audit = AuditService(db)
        auth = AuthService(db, audit)
        admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
        settings_page = SettingsPage(
            settings_service=SettingsService(cfg, db, audit),
            auth_service=auth,
            backup_service=BackupService(cfg, db, audit),
            audit_service=audit,
            get_current_user=lambda: admin,
        )
        tab_titles = [settings_page.tabs.tabText(i) for i in range(settings_page.tabs.count())]
        assert "About" in tab_titles
        settings_page.close()
    finally:
        db.engine.dispose()
