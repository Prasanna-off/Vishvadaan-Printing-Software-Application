"""Targeted Phase 12.1 tests: A4 Alignment, Production Print Safety, Migration v8, UI Cleanup."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.domain.templates import PrintTemplateSpec, TemplateFieldSpec
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.infrastructure.printing.physical_renderer import (
    A4AlignmentSpec,
    compute_a4_stationery_origin_mm,
    render_template_to_painter,
)
from app.services.app_service import AppService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.printer_profile_service import PrinterProfileService
from app.core.config import AppConfig
from app.core.paths import resolve_app_paths
from app.ui.main_window import MainWindow


def test_a4_alignment_origin_calculations() -> None:
    # Donation Receipt: 171 x 130 mm on A4 Portrait (210 x 297 mm)
    ox, oy, a4_w, a4_h = compute_a4_stationery_origin_mm(
        stationery_width_mm=171.0,
        stationery_height_mm=130.0,
        alignment=A4AlignmentSpec(paper_mode="a4", h_align="left", v_align="top"),
    )
    assert (ox, oy, a4_w, a4_h) == (0.0, 0.0, 210.0, 297.0)

    # Centre / Centre
    ox_c, oy_c, _, _ = compute_a4_stationery_origin_mm(
        stationery_width_mm=171.0,
        stationery_height_mm=130.0,
        alignment=A4AlignmentSpec(paper_mode="a4", h_align="centre", v_align="centre"),
    )
    assert ox_c == 19.5
    assert oy_c == 83.5

    # Cheque (213.5 x 94 mm) rotated 90 deg on A4 Portrait -> effective 94 x 213.5 mm
    ox_r, oy_r, _, _ = compute_a4_stationery_origin_mm(
        stationery_width_mm=213.5,
        stationery_height_mm=94.0,
        alignment=A4AlignmentSpec(paper_mode="a4", h_align="left", v_align="top", rotation_deg=90),
    )
    assert (ox_r, oy_r) == (0.0, 0.0)


def test_production_render_excludes_test_print_watermark() -> None:
    _app = QApplication.instance() or QApplication([])
    tpl = PrintTemplateSpec(
        id=1,
        template_type="payment_voucher",
        template_name="CashVoucher",
        version_number=3,
        stationery_format="shared_voucher",
        layout_side="single",
        width_mm=190.0,
        height_mm=126.0,
        orientation="landscape",
        status="draft",
        fields=[
            TemplateFieldSpec(
                field_key="payee",
                display_label="Payee",
                field_type="data",
                x_mm=30.0,
                y_mm=46.0,
                width_mm=100.0,
                height_mm=6.0,
                sample_text="Paid to",
            )
        ],
    )
    img = QImage(400, 300, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.white)
    p = QPainter(img)
    warnings = render_template_to_painter(
        p,
        tpl,
        {"payee": "Prasanna P"},
        include_scan=False,
        is_test_print=False,
        use_sample_fallback=False,
    )
    p.end()
    assert warnings == []


def test_migration_v8_a4_columns_exist(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "m8.db")
    ver, _ = run_migrations(db.engine)
    assert ver >= 11
    raw = db.engine.raw_connection()
    try:
        cols = {r[1] for r in raw.driver_connection.execute("PRAGMA table_info(template_printer_offsets);")}
        for expected in (
            "paper_mode",
            "a4_h_align",
            "a4_v_align",
            "a4_margin_left_mm",
            "a4_margin_right_mm",
            "a4_margin_top_mm",
            "a4_margin_bottom_mm",
            "a4_orientation",
            "a4_rotation_deg",
        ):
            assert expected in cols
    finally:
        raw.close()
        db.engine.dispose()


def test_global_search_removed_from_main_window(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    paths = resolve_app_paths(base_dir=tmp_path)
    cfg = AppConfig(paths=paths)
    db = DatabaseManager(paths.db_path)
    run_migrations(db.engine)
    service = AppService(cfg, db)
    try:
        win = MainWindow(service)
        assert not hasattr(win, "global_search")
        win.close()
    finally:
        db.engine.dispose()


def test_a4_alignment_persisted_independently_per_layout(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "a4_align.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
    pps = PrinterProfileService(db, audit)
    prof = pps.create_profile(admin, profile_name="Office Laser", printer_name="HP LaserJet")

    try:
        pps.save_a4_alignment(
            admin,
            printer_profile_id=prof.id,
            template_type="cheque_front",
            alignment=A4AlignmentSpec(
                paper_mode="a4",
                h_align="centre",
                v_align="top",
                margin_left_mm=5.0,
                orientation="landscape",
                rotation_deg=0,
            ),
        )
        pps.save_a4_alignment(
            admin,
            printer_profile_id=prof.id,
            template_type="donation_receipt",
            alignment=A4AlignmentSpec(paper_mode="stationery"),
        )

        cf = pps.get_a4_alignment(prof.id, "cheque_front")
        dr = pps.get_a4_alignment(prof.id, "donation_receipt")
        assert cf.paper_mode == "a4"
        assert cf.h_align == "centre"
        assert cf.margin_left_mm == 5.0
        assert cf.orientation == "landscape"
        assert dr.paper_mode == "stationery"

        reset_cf = pps.reset_a4_alignment(admin, printer_profile_id=prof.id, template_type="cheque_front")
        assert reset_cf.paper_mode == "stationery"
    finally:
        db.engine.dispose()
