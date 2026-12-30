"""Phase 3 tests: scan upload, template CRUD, versioning, coordinates, undo/redo, warnings, and UI."""

from __future__ import annotations

import hashlib
import os
from pathlib import Path

import pytest
from PIL import Image
from PySide6.QtWidgets import QApplication

from app.core.permissions import ROLE_GUEST, PermissionDeniedError
from app.domain.templates import (
    REUSABLE_FIELDS,
    STATIONERY_TYPES,
    TemplateFieldSpec,
    detect_boundary_warnings,
    detect_overlapping_fields,
    mm_to_px,
    px_to_mm,
)
from app.services.template_service import TemplateError, TemplateService
from app.ui.main_window import MainWindow
from app.ui.print_designer.canvas import StationeryCanvas
from main import bootstrap_application, build_phase2_services


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_phase3_env(tmp_path: Path):
    config, db, app_service = bootstrap_application(base_dir=tmp_path)
    audit, auth, settings, backup, session = build_phase2_services(config, db)
    templates = TemplateService(config, db, audit)
    admin = auth.create_initial_admin(
        username="admin", display_name="Admin", password="AdminPassword!1"
    )
    session.start_session(admin)
    return config, db, app_service, audit, auth, settings, backup, session, templates, admin


def _create_sample_image(path: Path, fmt: str = "PNG") -> bytes:
    img = Image.new("RGB", (200, 100), color=(250, 248, 240))
    img.save(path, format=fmt)
    return path.read_bytes()


def test_scan_upload_preserves_original_bytes_and_rejects_bad_ext(tmp_path: Path) -> None:
    config, db, _app, _audit, _auth, _settings, _backup, _sess, templates, admin = _make_phase3_env(tmp_path)
    try:
        for ext, fmt in ((".png", "PNG"), (".jpg", "JPEG"), (".jpeg", "JPEG")):
            src = tmp_path / f"blank{ext}"
            original_bytes = _create_sample_image(src, fmt)
            stored = templates.store_reference_scan(admin, src)
            assert stored.is_file()
            assert stored.parent == config.paths.templates_dir / "scans"
            assert hashlib.sha256(stored.read_bytes()).digest() == hashlib.sha256(original_bytes).digest()

        bad = tmp_path / "notes.txt"
        bad.write_text("not an image", encoding="utf-8")
        with pytest.raises(TemplateError):
            templates.store_reference_scan(admin, bad)
    finally:
        db.dispose()


def test_template_creation_all_types_invalid_dims_and_field_persistence(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, _auth, _settings, _backup, _sess, templates, admin = _make_phase3_env(tmp_path)
    try:
        # Invalid dimensions rejected.
        for w, h in ((0, 100), (100, -5), (-10, -10), (1500, 100)):
            with pytest.raises(ValueError):
                templates.create_template(
                    admin,
                    template_name="Bad Dim",
                    template_type="payment_voucher",
                    width_mm=w,
                    height_mm=h,
                    orientation="landscape",
                )

        # All five stationery types supported independently.
        for code, label in STATIONERY_TYPES:
            created = templates.create_template(
                admin,
                template_name=f"Test {label}",
                template_type=code,
                width_mm=180.5,
                height_mm=85.25,
                orientation="landscape",
            )
            assert created.id is not None
            assert created.status == "draft"
            assert created.version_number == 1
            assert created.width_mm == pytest.approx(180.5)
            assert created.height_mm == pytest.approx(85.25)

        # Field persistence including typography & formatting.
        pv = templates.list_templates(admin, template_type="payment_voucher")[0]
        full = templates.get_template(admin, pv.id)  # type: ignore[arg-type]
        full.fields = [
            TemplateFieldSpec(
                field_key="voucher_number",
                display_label="Voucher Number",
                x_mm=142.25,
                y_mm=12.5,
                width_mm=30.0,
                height_mm=7.5,
                font_family="Arial",
                font_size_pt=11.5,
                is_bold=True,
                is_italic=True,
                horizontal_alignment="right",
                vertical_alignment="center",
                wrap_mode="none",
                line_spacing=1.2,
                max_lines=1,
                is_visible=True,
                sample_text="BP/001",
                format_pattern="UPPER",
                z_order=0,
            ),
            TemplateFieldSpec(
                field_key="amount_words",
                display_label="Amount in Words",
                x_mm=20.0,
                y_mm=40.0,
                width_mm=110.0,
                height_mm=14.0,
                wrap_mode="word",
                max_lines=2,
                z_order=1,
            ),
        ]
        saved = templates.save_template_draft(admin, full)
        assert len(saved.fields) == 2
        f0 = saved.fields[0]
        assert f0.x_mm == pytest.approx(142.25)
        assert f0.y_mm == pytest.approx(12.5)
        assert f0.is_bold is True
        assert f0.is_italic is True
        assert f0.horizontal_alignment == "right"
        assert f0.vertical_alignment == "center"
        assert f0.format_pattern == "UPPER"
        assert f0.max_lines == 1
        assert len(REUSABLE_FIELDS) >= 15
    finally:
        db.dispose()


def test_versioning_approval_activation_archive_and_rbac(tmp_path: Path) -> None:
    _cfg, db, _app, _audit, auth, _settings, _backup, _sess, templates, admin = _make_phase3_env(tmp_path)
    try:
        v1 = templates.create_template(
            admin,
            template_name="Cheque Front v1",
            template_type="cheque_front",
            width_mm=202.0,
            height_mm=93.0,
            orientation="landscape",
        )
        assert v1.id is not None

        # Cannot activate a draft template.
        with pytest.raises(TemplateError):
            templates.activate_template(admin, v1.id)

        v1_approved = templates.approve_template(admin, v1.id)
        assert v1_approved.status == "approved"

        # Approved template cannot be edited in place.
        with pytest.raises(TemplateError):
            templates.save_template_draft(admin, v1_approved)

        v1_active = templates.activate_template(admin, v1.id)
        assert v1_active.is_active is True

        # Duplicate creates v2 draft; approving + activating v2 deactivates v1.
        v2 = templates.duplicate_template(admin, v1.id, new_name="Cheque Front v2")
        assert v2.id is not None
        assert v2.version_number == 2
        assert v2.status == "draft"
        templates.approve_template(admin, v2.id)
        templates.activate_template(admin, v2.id)

        assert templates.get_template(admin, v1.id).is_active is False
        assert templates.get_template(admin, v2.id).is_active is True

        # Archive clears active flag.
        archived = templates.archive_template(admin, v2.id)
        assert archived.status == "archived"
        assert archived.is_active is False

        # Guest cannot create or modify templates.
        auth.create_user(
            admin,
            username="guest_viewer",
            display_name="Guest",
            password="GuestPassword!1",
            role=ROLE_GUEST,
        )
        guest = auth.authenticate("guest_viewer", "GuestPassword!1")
        assert len(templates.list_templates(guest)) == 2
        with pytest.raises(PermissionDeniedError):
            templates.create_template(
                guest,
                template_name="Unauthorized",
                template_type="donation_receipt",
                width_mm=171.0,
                height_mm=130.0,
                orientation="landscape",
            )
    finally:
        db.dispose()


def test_coordinate_zoom_independence_and_boundary_overlap_warnings() -> None:
    # Conversion roundtrip at multiple zoom levels must stay invariant.
    for zoom in (0.5, 1.0, 1.75, 2.5):
        px = mm_to_px(73.4, zoom=zoom)
        assert px_to_mm(px, zoom=zoom) == pytest.approx(73.4)

    f1 = TemplateFieldSpec("payee", "Payee", x_mm=10.0, y_mm=10.0, width_mm=60.0, height_mm=10.0)
    f2 = TemplateFieldSpec("date", "Date", x_mm=55.0, y_mm=12.0, width_mm=30.0, height_mm=8.0)
    f_out = TemplateFieldSpec("remarks", "Remarks", x_mm=150.0, y_mm=20.0, width_mm=40.0, height_mm=10.0)

    boundary_warns = detect_boundary_warnings(170.0, 90.0, [f1, f2, f_out])
    assert len(boundary_warns) == 1
    assert boundary_warns[0].field_keys == ("remarks",)

    overlap_warns = detect_overlapping_fields([f1, f2, f_out])
    assert len(overlap_warns) == 1
    assert set(overlap_warns[0].field_keys) == {"payee", "date"}


def test_canvas_zoom_independence_and_undo_redo(qapp: QApplication) -> None:
    canvas = StationeryCanvas()
    field = TemplateFieldSpec(
        field_key="donor_name",
        display_label="Donor Name",
        x_mm=25.5,
        y_mm=30.25,
        width_mm=60.0,
        height_mm=8.0,
    )
    canvas.load_document(
        width_mm=180.0,
        height_mm=90.0,
        fields=[field],
        scan_path=None,
        read_only=False,
    )

    # Zooming must never alter stored mm coordinates.
    canvas.set_zoom(2.0)
    assert canvas.get_field("donor_name").x_mm == pytest.approx(25.5)  # type: ignore[union-attr]
    canvas.set_zoom(0.5)
    assert canvas.get_field("donor_name").y_mm == pytest.approx(30.25)  # type: ignore[union-attr]

    # Undo/redo move & add & delete.
    canvas.push_move_resize_command("donor_name", (25.5, 30.25, 60.0, 8.0), (40.0, 45.0, 60.0, 8.0))
    assert canvas.get_field("donor_name").x_mm == pytest.approx(40.0)  # type: ignore[union-attr]
    canvas.undo_stack.undo()
    assert canvas.get_field("donor_name").x_mm == pytest.approx(25.5)  # type: ignore[union-attr]
    canvas.undo_stack.redo()
    assert canvas.get_field("donor_name").x_mm == pytest.approx(40.0)  # type: ignore[union-attr]

    extra = TemplateFieldSpec("date", "Date", 10.0, 10.0, 25.0, 7.0)
    canvas.add_field(extra)
    assert len(canvas.get_fields()) == 2
    canvas.undo_stack.undo()
    assert len(canvas.get_fields()) == 1
    canvas.undo_stack.redo()
    assert len(canvas.get_fields()) == 2

    canvas.delete_field("date")
    assert len(canvas.get_fields()) == 1
    canvas.undo_stack.undo()
    assert len(canvas.get_fields()) == 2
    canvas.close()


def test_main_window_print_designer_smoke(qapp: QApplication, tmp_path: Path) -> None:
    _cfg, db, app_service, audit, auth, settings, backup, session, templates, admin = _make_phase3_env(tmp_path)
    try:
        t = templates.create_template(
            admin,
            template_name="Smoke Voucher",
            template_type="payment_voucher",
            width_mm=200.0,
            height_mm=100.0,
            orientation="landscape",
            fields=[
                TemplateFieldSpec("payee", "Payee", 20.0, 25.0, 80.0, 8.0),
            ],
        )
        win = MainWindow(
            app_service,
            session_manager=session,
            auth_service=auth,
            settings_service=settings,
            backup_service=backup,
            audit_service=audit,
            template_service=templates,
            on_lock_requested=lambda: None,
            on_logout_requested=lambda: None,
        )
        win.select_module("print_designer")
        assert win.print_designer_page is not None
        win.print_designer_page.load_template(t)
        assert win.print_designer_page.layers_list.count() == 1
        win.close()
    finally:
        db.dispose()
