"""Regression tests for Voucher Payee, Cheque Payee, and Individual Cheque Date Digit Mapping."""

from __future__ import annotations

import pytest

from app.domain.templates import PrintTemplateSpec, TemplateFieldSpec
from app.infrastructure.printing.physical_renderer import resolve_field_value
from app.services.cheque_service import (
    ChequeRecord,
    build_cheque_front_field_data,
    parse_cheque_date,
    parse_cheque_date_digits,
)
from app.services.voucher_service import VoucherRecord, build_voucher_field_data


def _make_voucher(category: str, number: str, payee: str) -> VoucherRecord:
    return VoucherRecord(
        id=1,
        financial_year="2026-27",
        category=category,
        sequence_number=1,
        voucher_number=number,
        voucher_type="cash_payment" if category == "CP" else "bank_payment",
        voucher_date="2026-12-28",
        payee_or_source=payee,
        amount_paise=100000,
        payment_mode="cash" if category == "CP" else "cheque",
        payment_reference="",
        purpose="Test purpose",
        expense_head_id=None,
        expense_head_name="General",
        cheque_id=None,
        cheque_number="149166" if category == "BP" else "",
        status="active",
        created_at="2026-12-28T00:00:00Z",
    )


def _make_cheque(payee: str = "A. M. Jain College", cheque_date: str = "2026-12-28") -> ChequeRecord:
    return ChequeRecord(
        id=1,
        cheque_book_id=1,
        cheque_number="149166",
        cheque_date=cheque_date,
        payee_name=payee,
        amount_paise=500000,
        payment_type="single",
        cheque_category="General",
        crossing_enabled=True,
        bank_name="Indian Bank",
        account_label="Main",
        student_name="",
        class_name="",
        fee_term="",
        remarks="",
        voucher_ref="",
        source_record_id=None,
        source_type="",
        import_batch_id=None,
        status="issued",
        lifecycle_status="issued",
        print_count_front=0,
        print_count_back=0,
        last_printed_front_at=None,
        last_printed_back_at=None,
        cancel_reason="",
        created_at="2026-12-28T00:00:00Z",
    )


def test_voucher_payee_renderer_cp_and_bp() -> None:
    cp = _make_voucher("CP", "CP/001", "Prasanna P")
    bp = _make_voucher("BP", "BP/001", "A. M. Jain College")

    payee_field = TemplateFieldSpec(
        field_key="payee",
        display_label="Payee / Paid To",
        field_type="data",
        x_mm=30.0,
        y_mm=46.0,
        width_mm=145.0,
        height_mm=5.0,
        sample_text="Paid to",
    )

    cp_data = build_voucher_field_data(cp)
    bp_data = build_voucher_field_data(bp)

    cp_rendered = resolve_field_value(payee_field, cp_data, {}, use_sample_fallback=False)
    bp_rendered = resolve_field_value(payee_field, bp_data, {}, use_sample_fallback=False)

    assert cp_rendered == "Prasanna P"
    assert bp_rendered == "A. M. Jain College"
    assert cp_rendered != "Paid to"
    assert bp_rendered != "Paid to"


def test_cheque_payee_and_individual_date_digits_renderer() -> None:
    cheque = _make_cheque(payee="A. M. Jain College", cheque_date="2026-12-28")
    data = build_cheque_front_field_data(cheque)

    payee_field = TemplateFieldSpec(
        field_key="payee",
        display_label="Payee / Paid To",
        field_type="data",
        x_mm=25.0,
        y_mm=19.0,
        width_mm=140.0,
        height_mm=7.0,
        sample_text="PAID TO ",
    )
    assert resolve_field_value(payee_field, data, {}, use_sample_fallback=False) == "A. M. Jain College"

    expected_digits = {
        "date_d1": "2",
        "date_d2": "8",
        "date_m1": "1",
        "date_m2": "2",
        "date_y1": "2",
        "date_y2": "0",
        "date_y3": "2",
        "date_y4": "6",
    }
    for key, expected in expected_digits.items():
        field = TemplateFieldSpec(
            field_key=key,
            display_label=key.upper(),
            field_type="data",
            x_mm=159.0,
            y_mm=7.0,
            width_mm=6.0,
            height_mm=6.0,
            horizontal_alignment="center",
            vertical_alignment="middle",
        )
        rendered = resolve_field_value(field, data, {}, use_sample_fallback=False)
        assert rendered == expected
        assert len(rendered) == 1


def test_cheque_date_leading_zeroes_leap_day_and_other_years() -> None:
    d_lead = parse_cheque_date_digits("05-03-2027")
    assert [d_lead[f"date_{k}"] for k in ("d1", "d2", "m1", "m2", "y1", "y2", "y3", "y4")] == [
        "0", "5", "0", "3", "2", "0", "2", "7"
    ]

    d_leap = parse_cheque_date_digits("29-02-2024")
    assert [d_leap[f"date_{k}"] for k in ("d1", "d2", "m1", "m2", "y1", "y2", "y3", "y4")] == [
        "2", "9", "0", "2", "2", "0", "2", "4"
    ]

    d_other = parse_cheque_date_digits("1999-11-09")
    assert [d_other[f"date_{k}"] for k in ("d1", "d2", "m1", "m2", "y1", "y2", "y3", "y4")] == [
        "0", "9", "1", "1", "1", "9", "9", "9"
    ]


def test_cheque_date_invalid_and_missing_rejected() -> None:
    for bad in ("", "   ", "31-02-2026", "not-a-date", "2026-13-01"):
        with pytest.raises(ValueError):
            parse_cheque_date(bad)

        cheque = _make_cheque(cheque_date=bad)
        data = build_cheque_front_field_data(cheque)
        assert data["date"] == ""
        for k in ("date_d1", "date_d2", "date_m1", "date_m2", "date_y1", "date_y2", "date_y3", "date_y4"):
            assert data[k] == ""


def test_cheque_optional_fields_and_aliases() -> None:
    cheque = _make_cheque(payee="A. M. Jain College", cheque_date="2026-12-28")
    cheque = ChequeRecord(**{**cheque.__dict__, "crossing_enabled": False, "remarks": ""})
    data = build_cheque_front_field_data(cheque)

    assert data["remarks"] == ""
    assert data["crossing_mark"] == ""
    assert data["paid_to"] == "A. M. Jain College"
    assert data["payee_line_1"] == "A. M. Jain College"
    assert data["d1"] == "2"
    assert data["y4"] == "6"


def test_crossed_vs_non_crossed_and_self_cheque_templates() -> None:
    crossed_cheque = _make_cheque(payee="A. M. Jain College", cheque_date="2026-12-28")
    non_crossed_cheque = ChequeRecord(**{**_make_cheque(payee="A. M. Jain College", cheque_date="2026-12-28").__dict__, "crossing_enabled": False})
    self_cheque = ChequeRecord(**{**_make_cheque(payee="SELF", cheque_date="2026-12-28").__dict__, "crossing_enabled": False})

    crossing_field = TemplateFieldSpec(
        field_key="crossing_mark",
        display_label="Crossing Mark (A/C Payee)",
        field_type="data",
        x_mm=5.0,
        y_mm=5.0,
        width_mm=34.0,
        height_mm=7.0,
        sample_text="A/C PAYEE ONLY",
    )
    payee_field = TemplateFieldSpec(
        field_key="payee",
        display_label="Payee / Paid To",
        field_type="data",
        x_mm=25.0,
        y_mm=19.0,
        width_mm=140.0,
        height_mm=7.0,
        sample_text="PAID TO ",
    )

    crossed_data = build_cheque_front_field_data(crossed_cheque)
    assert resolve_field_value(crossing_field, crossed_data, {"crossing_enabled": True}, use_sample_fallback=False) == "A/C PAYEE ONLY"
    assert resolve_field_value(payee_field, crossed_data, {}, use_sample_fallback=False) == "A. M. Jain College"

    non_crossed_data = build_cheque_front_field_data(non_crossed_cheque)
    assert resolve_field_value(crossing_field, non_crossed_data, {"crossing_enabled": False}, use_sample_fallback=False) == ""
    assert resolve_field_value(payee_field, non_crossed_data, {}, use_sample_fallback=False) == "A. M. Jain College"

    self_data = build_cheque_front_field_data(self_cheque)
    assert resolve_field_value(crossing_field, self_data, {"crossing_enabled": False}, use_sample_fallback=False) == ""
    assert resolve_field_value(payee_field, self_data, {}, use_sample_fallback=False) == "SELF"
