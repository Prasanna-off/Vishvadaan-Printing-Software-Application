"""Targeted Phase 12.2 tests: FY boundaries, posting, reversals, duplicates, carry-forward."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import (
    AccountingError,
    AccountingService,
    accounting_week_bounds,
    fy_label_for_date,
)
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService


def _setup(tmp_path: Path):
    db = DatabaseManager(tmp_path / "p12_2.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
    acct = AccountingService(db, audit)
    return db, admin, acct


def test_fy_boundaries_and_sunday_saturday_week() -> None:
    assert fy_label_for_date(date(2026, 3, 31)) == "2025-26"
    assert fy_label_for_date(date(2026, 4, 1)) == "2026-27"
    assert fy_label_for_date(date(2027, 3, 31)) == "2026-27"
    assert fy_label_for_date(date(2027, 4, 1)) == "2027-28"

    # 2026-12-29 is Tuesday -> Sunday 2026-12-27 to Saturday 2027-01-02
    sun, sat = accounting_week_bounds(date(2026, 12, 29))
    assert sun == date(2026, 12, 27)
    assert sat == date(2027, 1, 2)


def test_posting_contra_duplicate_and_reversal(tmp_path: Path) -> None:
    db, admin, acct = _setup(tmp_path)
    try:
        acct.ensure_financial_year("2026-27", opening_cash_paise=10000, opening_bank_paise=50000)

        # Income to cash
        tx1 = acct.post_transaction(
            admin,
            tx_date="2026-04-10",
            tx_type="income",
            account="cash",
            amount_paise=25000,
            cash_delta_paise=25000,
            bank_delta_paise=0,
            description="Donation",
            source_type="donation",
            source_id=1,
        )

        # Duplicate source posting blocked
        with pytest.raises(AccountingError, match="Duplicate"):
            acct.post_transaction(
                admin,
                tx_date="2026-04-10",
                tx_type="income",
                account="cash",
                amount_paise=25000,
                cash_delta_paise=25000,
                bank_delta_paise=0,
                source_type="donation",
                source_id=1,
            )

        # Contra: Cash -> Bank
        acct.post_transaction(
            admin,
            tx_date="2026-04-11",
            tx_type="contra",
            account="both",
            amount_paise=15000,
            cash_delta_paise=-15000,
            bank_delta_paise=15000,
            description="Cash deposit to bank",
        )

        bal = acct.get_balances("2026-27")
        assert bal.closing_cash_paise == 20000  # 10000 + 25000 - 15000
        assert bal.closing_bank_paise == 65000  # 50000 + 15000

        # Reversal of tx1
        rev = acct.reverse_transaction(admin, tx1.id, reason="Entered in error")
        assert rev.tx_type == "reversal"
        assert acct.get_transaction(tx1.id).is_reversed is True
        bal2 = acct.get_balances("2026-27")
        assert bal2.closing_cash_paise == -5000  # 20000 - 25000
    finally:
        db.engine.dispose()


def test_fy_close_lock_carry_forward_and_reopen(tmp_path: Path) -> None:
    db, admin, acct = _setup(tmp_path)
    try:
        acct.ensure_financial_year("2026-27", opening_cash_paise=10000, opening_bank_paise=40000)
        acct.post_transaction(
            admin,
            tx_date="2026-05-01",
            tx_type="expense",
            account="bank",
            amount_paise=5000,
            cash_delta_paise=0,
            bank_delta_paise=-5000,
            description="Cheque issue",
        )
        closed = acct.close_financial_year(admin, "2026-27", carry_forward=True)
        assert closed.is_locked is True

        # Locked FY rejects new postings
        with pytest.raises(AccountingError, match="locked"):
            acct.post_transaction(
                admin,
                tx_date="2026-06-01",
                tx_type="income",
                account="cash",
                amount_paise=1000,
                cash_delta_paise=1000,
                bank_delta_paise=0,
            )

        # Next FY received carried-forward opening balances
        nxt = acct.ensure_financial_year("2027-28")
        assert nxt.opening_cash_paise == 10000
        assert nxt.opening_bank_paise == 35000

        # Reopen with reason
        reopened = acct.reopen_financial_year(admin, "2026-27", reason="Audit adjustment")
        assert reopened.is_locked is False
    finally:
        db.engine.dispose()


def test_classifications_seed_and_crud(tmp_path: Path) -> None:
    db, admin, acct = _setup(tmp_path)
    try:
        acct.seed_default_classifications(admin)
        heads = acct.list_heads()
        codes = acct.list_type_codes()
        assert len(heads) >= 12
        assert any(c.code == "EDU_REIMB" for c in codes)
        assert any(c.code == "BOOKS" for c in codes)
    finally:
        db.engine.dispose()
