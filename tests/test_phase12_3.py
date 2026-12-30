"""Targeted Phase 12.3 tests: Cash Book, Bank Book, Contra, FD & Reversals."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtWidgets import QApplication

from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import AccountingService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.ui.accounting_page import AccountingBooksPage


def _setup(tmp_path: Path):
    db = DatabaseManager(tmp_path / "p12_3.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
    acct = AccountingService(db, audit)
    acct.ensure_financial_year("2026-27", opening_cash_paise=100000, opening_bank_paise=500000)
    return db, admin, acct


def test_cash_bank_contra_fd_and_reversals(tmp_path: Path) -> None:
    db, admin, acct = _setup(tmp_path)
    try:
        # Cash income (+200.00)
        acct.post_transaction(
            admin, tx_date="2026-04-05", tx_type="income", account="cash",
            amount_paise=20000, cash_delta_paise=20000, bank_delta_paise=0, description="Misc Cash",
        )
        # Bank charges (-50.00)
        acct.post_transaction(
            admin, tx_date="2026-04-06", tx_type="expense", account="bank",
            amount_paise=5000, cash_delta_paise=0, bank_delta_paise=-5000, description="SMS Charges",
        )
        # Contra withdrawal: Bank -> Cash (1000.00)
        c_tx = acct.post_transaction(
            admin, tx_date="2026-04-07", tx_type="contra", account="both",
            amount_paise=100000, cash_delta_paise=100000, bank_delta_paise=-100000, description="Self Cheque",
        )
        # FD creation (-2000.00 from bank)
        acct.post_transaction(
            admin, tx_date="2026-04-08", tx_type="fd_transfer", account="bank",
            amount_paise=200000, cash_delta_paise=0, bank_delta_paise=-200000, description="FD-001",
        )

        bal = acct.get_balances("2026-27")
        assert bal.closing_cash_paise == 220000  # 100000 + 20000 + 100000
        assert bal.closing_bank_paise == 195000  # 500000 - 5000 - 100000 - 200000

        # Reverse contra atomically restores both balances
        acct.reverse_transaction(admin, c_tx.id, reason="Cancelled withdrawal")
        bal2 = acct.get_balances("2026-27")
        assert bal2.closing_cash_paise == 120000
        assert bal2.closing_bank_paise == 295000

        assert len(acct.list_transactions(fy_label="2026-27", account="cash")) >= 2
        assert len(acct.list_transactions(fy_label="2026-27", account="bank")) >= 4
    finally:
        db.engine.dispose()


def test_accounting_books_page_renders_and_refreshes(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    db, admin, acct = _setup(tmp_path)
    try:
        page = AccountingBooksPage(
            accounting_service=acct,
            get_current_user=lambda: admin,
            get_selected_fy=lambda: "2026-27",
        )
        page.refresh_all()
        assert page.tabs.count() == 5
        assert "1,000.00" in page.cash_summary.text()
        assert "5,000.00" in page.bank_summary.text()
    finally:
        db.engine.dispose()
