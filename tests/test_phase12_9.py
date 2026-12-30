"""Phase 12.9: Production Initialization (FY 2027-28) and Financial Reconciliation tests."""

from __future__ import annotations

from pathlib import Path

import pytest
from sqlalchemy import text

from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import AccountingService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.cheque_service import ChequeService
from app.services.donation_service import DonationService
from app.services.financial_integration_service import FinancialIntegrationService
from app.services.production_init_service import ProductionInitError, ProductionInitService
from app.services.student_donor_service import DonorMasterService, StudentMasterService


def test_production_initialization_fy_2027_28(tmp_path: Path) -> None:
    src_db_path = tmp_path / "testing.db"
    db = DatabaseManager(src_db_path)
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", password="Admin@1234", display_name="Admin")

    acct = AccountingService(db, audit)
    fi = FinancialIntegrationService(db, acct)
    donations = DonationService(db, audit, financial_integration=fi)
    cheques = ChequeService(db, audit, financial_integration=fi)
    students = StudentMasterService(db, audit)
    donors = DonorMasterService(db, audit)

    # Seed master data + test financial transactions
    students.create_student(admin, student_code="S01", student_name="Active Student", academic_year="2026-27")
    s_arch = students.create_student(admin, student_code="S02", student_name="Archived Student", academic_year="2026-27")
    students.archive_student(admin, s_arch.id)
    donors.create_donor(admin, name="Active Donor", donor_serial="D01")
    acct.create_head(admin, name="Scholarship", category="expense")
    donations.create_donation(admin, donor_name="Active Donor", donation_date="2026-04-10", amount_paise=50000, payment_method="cash")
    c = cheques.create_cheque(admin, cheque_number="100001", cheque_date="2026-04-12", payee_name="College", amount_paise=10000, cheque_category="scholarship")
    cheques.set_lifecycle_status(admin, c.id, "issued")

    prod_init = ProductionInitService(db, audit)
    prod_db_path = tmp_path / "production_2027_28.db"
    backup_dir = tmp_path / "backups"

    with pytest.raises(ProductionInitError):
        prod_init.initialize_production_database(
            admin,
            target_db_path=prod_db_path,
            backup_dir=backup_dir,
            opening_cash_paise=100000,
            opening_bank_paise=500000,
            confirmed=False,
        )

    res = prod_init.initialize_production_database(
        admin,
        target_db_path=prod_db_path,
        backup_dir=backup_dir,
        opening_cash_paise=100000,
        opening_bank_paise=500000,
        confirmed=True,
    )
    assert res.production_db_path.exists()
    assert res.backup_path.exists()
    assert res.retained_students == 1  # Archived student excluded
    assert res.retained_donors == 1
    assert res.retained_heads == 1

    # Verify production DB has zero test financial records and clean FY 2027-28 opening balances
    prod_db = DatabaseManager(prod_db_path)
    with prod_db.session_scope() as s:
        assert s.execute(text("SELECT COUNT(*) FROM donations;")).scalar_one() == 0
        assert s.execute(text("SELECT COUNT(*) FROM cheques;")).scalar_one() == 0
        assert s.execute(text("SELECT COUNT(*) FROM accounting_transactions;")).scalar_one() == 0
        fy = s.execute(text("SELECT fy_label, opening_cash_paise, opening_bank_paise FROM financial_years;")).fetchone()
        assert fy == ("2027-28", 100000, 500000)
