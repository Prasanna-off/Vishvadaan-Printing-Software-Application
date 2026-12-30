"""Phase 12.7 targeted tests: Fund Flow Statement, Donor Summary Matrix, and ledger reports."""

from __future__ import annotations

from pathlib import Path

from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import AccountingService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.cheque_service import ChequeService
from app.services.donation_service import DonationService
from app.services.financial_integration_service import FinancialIntegrationService
from app.services.report_service import ReportFilters, ReportService


def _setup(tmp_path: Path):
    db = DatabaseManager(tmp_path / "test12_7.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", password="Admin@1234", display_name="Admin")
    acct = AccountingService(db, audit)
    fi = FinancialIntegrationService(db, acct)
    donations = DonationService(db, audit, financial_integration=fi)
    cheques = ChequeService(db, audit, financial_integration=fi)
    reports = ReportService(db, audit)
    return admin, acct, donations, cheques, reports


def test_fund_flow_and_donor_summary_and_books(tmp_path: Path) -> None:
    admin, acct, donations, cheques, reports = _setup(tmp_path)

    acct.ensure_financial_year("2026-27", opening_cash_paise=10000, opening_bank_paise=50000)

    # Prior week donation (2026-04-06)
    donations.create_donation(admin, donor_name="Donor X", donation_date="2026-04-06", amount_paise=20000, payment_method="cash")
    # Current week donation (2026-04-14) + self cheque (contra) + scholarship cheque
    donations.create_donation(admin, donor_name="Donor X", donation_date="2026-04-14", amount_paise=30000, payment_method="upi")
    c_self = cheques.create_cheque(admin, cheque_number="300001", cheque_date="2026-04-14", payee_name="Self", amount_paise=5000, cheque_category="self")
    cheques.set_lifecycle_status(admin, c_self.id, "issued")
    c_sch = cheques.create_cheque(admin, cheque_number="300002", cheque_date="2026-04-14", payee_name="College", amount_paise=12000, cheque_category="scholarship", student_name="Ravi")
    cheques.set_lifecycle_status(admin, c_sch.id, "issued")

    ff = reports.run_report(admin, "fund_flow_statement", ReportFilters(date_to="2026-04-18", financial_year="2026-27"))
    assert ff.columns == ["Cash This Week", "Cash This Year", "Description", "Bank This Week", "Bank This Year"]
    closing = next(r for r in ff.rows if r[2] == "Closing Balance")
    assert closing[0] == closing[1]  # Cash This Week == Cash This Year
    assert closing[3] == closing[4]  # Bank This Week == Bank This Year
    assert any(r[2] == "Total Educational Assistance" for r in ff.rows)
    assert any(r[2] == "Total Donations (Cash + Bank)" for r in ff.rows)

    # Donor summary matrix
    dm = reports.run_report(admin, "donor_summary_matrix", ReportFilters(financial_year="2026-27"))
    assert dm.columns[0:3] == ["S.No", "Donor Name", "Apr"]
    assert dm.columns[-1] == "Total"
    assert dm.total_amount_paise == 50000

    # Additional reports
    for key in ("cash_book", "bank_book", "student_assistance_history", "educational_assistance_summary", "grouped_cheque_register", "contra_report"):
        res = reports.run_report(admin, key, ReportFilters(date_from="2026-04-01", date_to="2026-04-30"))
        assert res.report_key == key

    # Excel export smoke check
    xlsx_path = reports.export_to_excel(admin, ff, tmp_path / "fund_flow.xlsx")
    assert xlsx_path.exists()
