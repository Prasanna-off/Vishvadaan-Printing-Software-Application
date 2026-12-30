"""Targeted Phase 12.5 tests: Donation, Cheque, Voucher, Contra & Clearance integration."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import AccountingError, AccountingService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.financial_integration_service import FinancialIntegrationService


def _setup(tmp_path: Path):
    db = DatabaseManager(tmp_path / "p12_5.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
    acct = AccountingService(db, audit)
    acct.ensure_financial_year("2026-27", opening_cash_paise=100000, opening_bank_paise=500000)
    integ = FinancialIntegrationService(db, acct)
    return db, admin, acct, integ


def test_donation_cheque_voucher_contra_and_cancellation(tmp_path: Path) -> None:
    db, admin, acct, integ = _setup(tmp_path)
    try:
        # 1. Cash donation (+500.00) & Bank donation (+1000.00)
        integ.post_donation(admin, donation_id=1, tx_date="2026-04-10", amount_paise=50000, payment_mode="cash")
        integ.post_donation(admin, donation_id=2, tx_date="2026-04-10", amount_paise=100000, payment_mode="neft")

        # Duplicate donation posting blocked
        with pytest.raises(AccountingError, match="Duplicate"):
            integ.post_donation(admin, donation_id=1, tx_date="2026-04-10", amount_paise=50000, payment_mode="cash")

        # 2. Cheque issued (-2000.00 from bank)
        integ.post_cheque_issued(admin, cheque_id=10, tx_date="2026-04-12", amount_paise=200000, cheque_category="institution")

        # 3. Bank voucher linked to cheque_id=10 must NOT duplicate deduction
        assert integ.post_cash_voucher(admin, voucher_id=20, tx_date="2026-04-12", amount_paise=200000, cheque_id=10) is None

        # 4. Cash voucher (-300.00 from cash)
        integ.post_cash_voucher(admin, voucher_id=21, tx_date="2026-04-13", amount_paise=30000, cheque_id=None)

        # 5. Self-cheque withdrawal (contra: bank -1000.00, cash +1000.00)
        integ.post_cheque_issued(admin, cheque_id=11, tx_date="2026-04-14", amount_paise=100000, cheque_category="self")

        bal = acct.get_balances("2026-27")
        assert bal.closing_cash_paise == 220000  # 100000 + 50000 - 30000 + 100000
        assert bal.closing_bank_paise == 300000  # 500000 + 100000 - 200000 - 100000

        # 6. Cancel self-cheque reverses both balances atomically
        integ.cancel_issued_cheque(admin, cheque_id=11, reason="Cancelled self cheque")
        bal2 = acct.get_balances("2026-27")
        assert bal2.closing_cash_paise == 120000
        assert bal2.closing_bank_paise == 400000
    finally:
        db.engine.dispose()
