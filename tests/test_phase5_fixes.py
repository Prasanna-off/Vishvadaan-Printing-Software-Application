"""Tests for Phase 5 Donation Receipt Fixes: 2-line payee wrapping & centralized data binding."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter
from PySide6.QtWidgets import QApplication

from app.domain.templates import PrintTemplateSpec, TemplateFieldSpec
from app.domain.text_wrap import wrap_payee_name
from app.infrastructure.printing.physical_renderer import (
    render_template_to_painter,
    resolve_field_value,
)
from app.services.donation_service import (
    DonationRecord,
    DonationService,
    build_receipt_field_data,
)
from main import bootstrap_application, build_phase2_services


@pytest.fixture(scope="session")
def qapp() -> QApplication:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    app = QApplication.instance()
    if app is None:
        app = QApplication([])
    return app


def _make_record(donor_name: str, **overrides) -> DonationRecord:
    base = dict(
        id=1,
        donor_id=1,
        donor_name=donor_name,
        donation_date="2026-12-28",
        amount_paise=200000,
        payment_mode="bank_transfer",
        payment_method="upi",
        payment_reference="UPI98765",
        cheque_number="",
        bank_name="",
        purpose="Donation towards Trust Activities",
        description="",
        source_record_id=None,
        source_type="manual",
        import_batch_id=None,
        status="active",
        receipt_print_status="pending",
        last_printed_at=None,
        print_count=0,
        void_reason=None,
        created_at="2026-12-28T10:00:00+00:00",
        updated_at=None,
    )
    base.update(overrides)
    return DonationRecord(**base)


def test_payee_wrap_exact_33_chars() -> None:
    name = "A" * 33
    res = wrap_payee_name(name)
    assert res.line1 == name
    assert res.line2 == ""
    assert res.fits_two_lines is True


def test_payee_wrap_exceeding_33_by_one_word() -> None:
    res = wrap_payee_name("Vishvadaan Educational Charitable Trust")
    assert res.line1 == "Vishvadaan Educational Charitable"
    assert len(res.line1) == 33
    assert res.line2 == "Trust"
    assert res.fits_two_lines is True


def test_payee_wrap_kannan_k_leaves_second_line_blank() -> None:
    res = wrap_payee_name("Kannan K")
    assert res.line1 == "Kannan K"
    assert res.line2 == ""
    assert res.fits_two_lines is True


def test_payee_wrap_single_word_longer_than_33_chars_never_splits() -> None:
    long_word = "S" * 40
    res = wrap_payee_name(long_word)
    assert res.line1 == long_word
    assert res.line2 == ""
    assert res.fits_two_lines is False
    assert "not split" in res.warning.lower()


def test_payee_wrap_exceeding_two_lines_reports_warning() -> None:
    very_long = " ".join(["Foundation"] * 12)
    res = wrap_payee_name(very_long, max_line1_chars=33, max_line2_chars=33)
    assert res.fits_two_lines is False
    assert res.overflow_text != ""
    assert "exceeds two physical lines" in res.warning.lower()


def test_centralized_receipt_binding_and_no_sample_text_fallback() -> None:
    rec = _make_record("Kannan K", payment_reference="", cheque_number="")
    data = build_receipt_field_data(rec)

    assert data["donor_name"] == "Kannan K"
    assert data["payee"] == "Kannan K"
    assert data["payee_line_1"] == "Kannan K"
    assert data["payee_copy"] == ""
    assert data["payee_line_2"] == ""
    assert data["date"] == "28-12-2026"
    assert data["amount_digits"] == "2,000.00"
    assert data["amount_words"] == "Rupees Two Thousand Only"
    assert data["payment_mode"] == "UPI"
    assert data["cheque_number"] == ""
    assert "receipt_number" not in data

    # Live DR template fields matching the user's real SQLite schema.
    f_p1 = TemplateFieldSpec("payee", "Payee / Received From", 90, 50, 70, 5, sample_text="Payee Name 1st half")
    f_p2 = TemplateFieldSpec("payee_copy", "Payee / Received From", 10, 60, 150, 5, sample_text="Payee Name 2nd half")
    f_opt = TemplateFieldSpec("cheque_number", "Cheque / Ref Number", 65, 80, 90, 7, sample_text="000123")
    f_unknown = TemplateFieldSpec("extra_optional", "Optional", 10, 10, 30, 5, sample_text="SAMPLE_PLACEHOLDER")

    ctx = {"document_category": "DR"}
    assert resolve_field_value(f_p1, data, ctx, use_sample_fallback=False) == "Kannan K"
    assert resolve_field_value(f_p2, data, ctx, use_sample_fallback=False) == ""
    assert resolve_field_value(f_opt, data, ctx, use_sample_fallback=False) == ""
    assert resolve_field_value(f_unknown, data, ctx, use_sample_fallback=False) == ""

    # Confirm designer mode (use_sample_fallback=True) still shows sample placeholders.
    assert resolve_field_value(f_p1, {}, ctx, use_sample_fallback=True) == "Payee Name 1st half"
    assert resolve_field_value(f_p2, {}, ctx, use_sample_fallback=True) == "Payee Name 2nd half"


def test_long_donor_name_binds_across_payee_and_payee_copy() -> None:
    rec = _make_record("Vishvadaan Educational Charitable Trust")
    data = build_receipt_field_data(rec)
    assert data["payee"] == "Vishvadaan Educational Charitable"
    assert data["payee_copy"] == "Trust"


def test_render_real_donation_excludes_scan_and_samples(qapp: QApplication, tmp_path: Path) -> None:
    tpl = PrintTemplateSpec(
        id=5,
        template_type="donation_receipt",
        version_number=1,
        template_name="DonationReceipt",
        width_mm=171.0,
        height_mm=130.0,
        orientation="landscape",
        fields=[
            TemplateFieldSpec("payee", "Payee 1", 90, 50, 70, 5, sample_text="Payee Name 1st half"),
            TemplateFieldSpec("payee_copy", "Payee 2", 10, 60, 150, 5, sample_text="Payee Name 2nd half"),
            TemplateFieldSpec("date", "Date", 135, 40, 30, 7, sample_text="01-04-2026"),
        ],
    )
    rec = _make_record("Kannan K")
    data = build_receipt_field_data(rec)

    img = QImage(400, 300, QImage.Format.Format_ARGB32)
    img.fill(Qt.GlobalColor.white)
    painter = QPainter(img)
    warnings = render_template_to_painter(
        painter,
        tpl,
        data,
        dpi_x=96.0,
        dpi_y=96.0,
        context={"document_category": "DR"},
        include_scan=False,
        is_test_print=False,
        use_sample_fallback=False,
    )
    painter.end()
    assert warnings == []
