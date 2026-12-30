"""Targeted tests for Bug Fix 02: Preview, Cheques, Vouchers (Contra/BR/Others), Fund Flow & FY Closing."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import QApplication

from app.core.config import AppConfig
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import AccountingError, AccountingService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.cheque_service import ChequeError, ChequeService
from app.services.financial_integration_service import FinancialIntegrationService
from app.services.report_service import ReportFilters, ReportService
from app.services.voucher_service import VoucherError, VoucherService
from app.ui.preview_viewport import PreviewViewport


def test_preview_viewport_fit_and_zoom() -> None:
    _app = QApplication.instance() or QApplication([])
    vp = PreviewViewport()
    vp.resize(600, 450)
    pm = QPixmap(1400, 990)
    pm.fill()
    vp.set_pixmap(pm)
    assert vp._mode == "fit_window"
    assert vp._zoom < 1.0
    vp.set_zoom(1.0)
    assert vp._mode == "manual"
    assert vp.zoom_label.text() == "100%"
    vp.fit_width()
    assert vp._mode == "fit_width"
    vp.close()


def test_cheques_categories_and_cancellation(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "chq2.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
    acc = AccountingService(db, audit)
    acc.ensure_financial_year("2026-27", opening_cash_paise=100000, opening_bank_paise=1000000)
    fi = FinancialIntegrationService(db, acc)
    cs = ChequeService(db, audit, financial_integration=fi)

    try:
        # Book & Stationery category
        c_book = cs.create_cheque(
            admin,
            cheque_number="000101",
            cheque_date="2026-05-01",
            payee_name="Book Depot",
            amount_paise=50000,
            cheque_category="book_stationery",
        )
        assert c_book.cheque_category == "book_stationery"

        # Unissued cancel -> no bank deduction/credit
        cs.cancel_cheque(admin, c_book.id, reason="Spoiled leaf")
        bal = acc.get_balances("2026-27")
        assert bal.closing_bank_paise == 1000000

        # Issued uncleared cancel -> reverses bank deduction once
        c_iss = cs.create_cheque(
            admin,
            cheque_number="000102",
            cheque_date="2026-05-02",
            payee_name="Student A",
            amount_paise=200000,
            cheque_category="scholarship",
        )
        cs.set_lifecycle_status(admin, c_iss.id, "issued")
        assert acc.get_balances("2026-27").closing_bank_paise == 800000
        cs.cancel_cheque(admin, c_iss.id, reason="Lost cheque")
        assert acc.get_balances("2026-27").closing_bank_paise == 1000000

        # Cleared cheque cannot be cancelled directly
        c_clr = cs.create_cheque(
            admin,
            cheque_number="000103",
            cheque_date="2026-05-03",
            payee_name="Student B",
            amount_paise=100000,
            cheque_category="scholarship",
        )
        cs.set_lifecycle_status(admin, c_clr.id, "issued")
        with db.session_scope() as s:
            from sqlalchemy import text
            s.execute(text("UPDATE cheques SET cleared_date = '2026-05-05' WHERE id = :id;"), {"id": c_clr.id})
        with pytest.raises(ChequeError, match="Cleared cheques cannot be cancelled"):
            cs.cancel_cheque(admin, c_clr.id, reason="Test")
    finally:
        db.engine.dispose()


def test_voucher_categories_contra_br_others_and_fy_closing(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "vch2.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
    acc = AccountingService(db, audit)
    acc.ensure_financial_year("2026-27", opening_cash_paise=100000, opening_bank_paise=1000000)
    fi = FinancialIntegrationService(db, acc)
    cs = ChequeService(db, audit, financial_integration=fi)
    vs = VoucherService(db, audit, financial_integration=fi)

    try:
        # Self-cheque BP blocked
        c_self = cs.create_cheque(
            admin,
            cheque_number="000201",
            cheque_date="2026-06-01",
            payee_name="SELF",
            amount_paise=100000,
            cheque_category="self",
        )
        with pytest.raises(VoucherError, match="Contra category"):
            vs.create_voucher(
                admin,
                category="BP",
                voucher_date="2026-06-01",
                payee_or_source="SELF",
                amount_paise=100000,
                cheque_id=c_self.id,
            )

        # Contra voucher
        v_contra = vs.create_voucher(
            admin,
            category="CONTRA",
            voucher_date="2026-06-01",
            payee_or_source="SELF",
            amount_paise=100000,
            cheque_id=c_self.id,
        )
        assert v_contra.voucher_number == "Contra/01"

        # BR FD principal + interest
        v_br1 = vs.create_voucher(
            admin,
            category="BR",
            voucher_date="2026-06-10",
            payee_or_source="SBI FD",
            amount_paise=500000,
            br_subtype="fd_principal",
        )
        assert v_br1.voucher_number == "BR/01-V"
        v_br1a = vs.create_voucher(
            admin,
            category="BR",
            voucher_date="2026-06-10",
            payee_or_source="SBI FD Interest",
            amount_paise=35000,
            br_subtype="fd_interest",
            parent_voucher_id=v_br1.id,
        )
        assert v_br1a.voucher_number == "BR/01A-V"

        # OTHERS requires classification
        with pytest.raises(VoucherError, match="classification"):
            vs.create_voucher(
                admin,
                category="OTHERS",
                voucher_date="2026-06-12",
                payee_or_source="Misc",
                amount_paise=5000,
            )
        v_oth = vs.create_voucher(
            admin,
            category="OTHERS",
            voucher_date="2026-06-12",
            payee_or_source="Misc",
            amount_paise=5000,
            accounting_classification="expense",
        )
        assert v_oth.voucher_number == "OTH/001"

        # FY Closing: locks 2026-27, carries forward balances, resets sequences in 2027-28
        bal_26 = acc.get_balances("2026-27")
        acc.close_financial_year(admin, "2026-27", carry_forward=True)
        assert acc.is_fy_locked("2026-27") is True
        bal_27 = acc.get_balances("2027-28")
        assert bal_27.opening_cash_paise == bal_26.closing_cash_paise
        assert bal_27.opening_bank_paise == bal_26.closing_bank_paise

        # Locked FY blocks new postings
        with pytest.raises(AccountingError, match="locked"):
            acc.post_transaction(
                admin,
                tx_date="2026-06-15",
                tx_type="expense",
                account="cash",
                amount_paise=1000,
                cash_delta_paise=-1000,
                bank_delta_paise=0,
                description="Blocked",
            )
    finally:
        db.engine.dispose()


def test_fund_flow_and_educational_summary(tmp_path: Path) -> None:
    db = DatabaseManager(tmp_path / "ff2.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
    acc = AccountingService(db, audit)
    acc.ensure_financial_year("2026-27", opening_cash_paise=10000, opening_bank_paise=50000)
    rs = ReportService(db, audit)

    try:
        res = rs.run_report(
            admin,
            "fund_flow_statement",
            ReportFilters(financial_year="2026-27", date_from="2026-04-01", date_to="2026-04-30"),
        )
        assert res.report_key == "fund_flow_statement"
        assert len(res.rows) > 0
    finally:
        db.engine.dispose()
