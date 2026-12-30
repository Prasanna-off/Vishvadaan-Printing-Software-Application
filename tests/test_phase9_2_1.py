"""Phase 9.2.1 — Audit, Cheque Book Range/Lifecycle & Voucher Mapping tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.cheque_service import ChequeError
from app.services.voucher_service import build_voucher_field_data
from tests.test_phase8_1 import _make_env


def test_phase9_2_1_cheque_book_149110_to_149210_and_range_validation(tmp_path: Path) -> None:
    _cfg, db, _log, _audit, _auth, _s, _b, _sess, _t, _p, _c, _pr, _d, cheques, _v, _r, _e, admin = _make_env(tmp_path)
    try:
        book = cheques.create_cheque_book(
            admin,
            bank_name="Indian Bank",
            account_label="Trust Main",
            starting_number="149110",
            ending_number="149210",
        )
        assert book.total_leaves == 101
        assert book.remaining_leaves == 101

        # Outside range rejected
        with pytest.raises(ChequeError, match="outside the cheque book range"):
            cheques.create_cheque(
                admin,
                cheque_book_id=book.id,
                cheque_number="149109",
                cheque_date="2026-12-28",
                payee_name="Too Low",
                amount_paise=10000,
                cheque_category="other",
            )
        with pytest.raises(ChequeError, match="outside the cheque book range"):
            cheques.create_cheque(
                admin,
                cheque_book_id=book.id,
                cheque_number="149211",
                cheque_date="2026-12-28",
                payee_name="Too High",
                amount_paise=10000,
                cheque_category="other",
            )

        # Last valid cheque number accepted
        c_last = cheques.create_cheque(
            admin,
            cheque_book_id=book.id,
            cheque_number="149210",
            cheque_date="2026-12-28",
            payee_name="Last Valid",
            amount_paise=10000,
            cheque_category="other",
        )
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 101

        # Ready -> 101 remaining
        cheques.set_lifecycle_status(admin, c_last.id, "ready")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 101

        # Printed -> 101 remaining
        cheques.mark_cheque_printed(admin, c_last.id, side="front")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 101

        # Issued -> 100 remaining; duplicate issue -> raises ChequeError, still 100 remaining
        cheques.set_lifecycle_status(admin, c_last.id, "issued")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 100
        with pytest.raises(ChequeError):
            cheques.set_lifecycle_status(admin, c_last.id, "issued")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 100

        # Cancelled -> 99 remaining
        c2 = cheques.create_cheque(
            admin,
            cheque_book_id=book.id,
            cheque_number="149110",
            cheque_date="2026-12-28",
            payee_name="Cancelled Leaf",
            amount_paise=10000,
            cheque_category="other",
        )
        cheques.cancel_cheque(admin, c2.id, reason="Spoiled")
        assert cheques.get_cheque_book(admin, book.id).remaining_leaves == 99
    finally:
        db.dispose()


def test_phase9_2_1_voucher_payee_mapping_cp_and_bp(tmp_path: Path) -> None:
    _cfg, db, _log, _audit, _auth, _s, _b, _sess, _t, _p, _c, _pr, _d, _ch, vouchers, _r, _e, admin = _make_env(tmp_path)
    try:
        cp = vouchers.create_voucher(
            admin,
            category="CP",
            voucher_date="2026-12-28",
            payee_or_source="Ramesh Kumar",
            amount_paise=50000,
            purpose="Office stationery",
        )
        bp = vouchers.create_voucher(
            admin,
            category="BP",
            voucher_date="2026-12-28",
            payee_or_source="ABC College",
            amount_paise=250000,
            purpose="Scholarship fee",
        )
        cp_data = build_voucher_field_data(cp)
        bp_data = build_voucher_field_data(bp)
        assert cp_data["payee"] == "Ramesh Kumar"
        assert cp_data["paid_to"] == "Ramesh Kumar"
        assert bp_data["payee"] == "ABC College"
        assert bp_data["paid_to"] == "ABC College"
    finally:
        db.dispose()
