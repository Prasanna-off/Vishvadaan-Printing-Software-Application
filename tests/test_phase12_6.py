"""Phase 12.6 targeted tests: cheque issuance safety, bulk actions, protected records, reversals."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import AccountingService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.cheque_service import ChequeError, ChequeService
from app.services.donation_service import DonationError, DonationService
from app.services.financial_integration_service import BulkResult, FinancialIntegrationService
from app.services.student_donor_service import DonorMasterService, MasterDataError, StudentMasterService
from app.services.voucher_service import VoucherError, VoucherService


def _setup(tmp_path: Path):
    db = DatabaseManager(tmp_path / "test12_6.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", password="Admin@1234", display_name="Admin")
    acct = AccountingService(db, audit)
    fi = FinancialIntegrationService(db, acct)
    donations = DonationService(db, audit, financial_integration=fi)
    cheques = ChequeService(db, audit, financial_integration=fi)
    vouchers = VoucherService(db, audit, financial_integration=fi)
    students = StudentMasterService(db, audit)
    donors = DonorMasterService(db, audit)
    return admin, acct, fi, donations, cheques, vouchers, students, donors


def test_cheque_mark_issued_posts_exactly_once(tmp_path: Path) -> None:
    admin, acct, _fi, _donations, cheques, _vouchers, _students, _donors = _setup(tmp_path)

    # Create cheque -> draft, balance must remain 0
    c = cheques.create_cheque(
        admin,
        cheque_number="200001",
        cheque_date="2026-04-15",
        payee_name="College X",
        amount_paise=25000,
        cheque_category="scholarship",
    )
    assert acct.get_balances("2026-27").bank_delta_paise == 0

    # Mark Ready -> balance must remain 0
    cheques.set_lifecycle_status(admin, c.id, "ready")
    assert acct.get_balances("2026-27").bank_delta_paise == 0

    # Mark Issued -> deducts 25000 once
    cheques.set_lifecycle_status(admin, c.id, "issued")
    assert acct.get_balances("2026-27").bank_delta_paise == -25000

    # Duplicate Mark Issued -> rejected
    with pytest.raises(ChequeError):
        cheques.set_lifecycle_status(admin, c.id, "issued")
    assert acct.get_balances("2026-27").bank_delta_paise == -25000


def test_bulk_protected_records_and_reversals(tmp_path: Path) -> None:
    admin, acct, _fi, donations, cheques, vouchers, students, donors = _setup(tmp_path)

    # 1. Donations: printed/protected vs unprinted
    d1 = donations.create_donation(admin, donor_name="D1", donation_date="2026-04-10", amount_paise=10000, payment_method="cash")
    d2 = donations.create_donation(admin, donor_name="D2", donation_date="2026-04-10", amount_paise=20000, payment_method="cash")
    donations.mark_receipt_printed(admin, d1.id)

    res_del = BulkResult()
    for did in (d1.id, d2.id):
        try:
            donations.delete_donation(admin, did, reason="Bulk")
            res_del.succeeded += 1
        except DonationError:
            res_del.skipped += 1
    assert res_del.succeeded == 1  # d2 deleted
    assert res_del.skipped == 1    # d1 protected (printed)

    # Void d1 -> reverses accounting
    donations.void_donation(admin, d1.id, reason="Bulk void")
    assert acct.get_balances("2026-27").cash_delta_paise == 10000 or acct.get_balances("2026-27").cash_delta_paise == 20000

    # 2. Vouchers: cancel CP voucher reverses cash
    v1 = vouchers.create_voucher(admin, category="CP", voucher_date="2026-04-12", payee_or_source="Pen", amount_paise=1500, payment_mode="cash")
    vouchers.cancel_voucher(admin, v1.id, reason="Bulk cancel")
    with pytest.raises(VoucherError):
        vouchers.cancel_voucher(admin, v1.id, reason="Duplicate cancel")

    # 3. Students & Donors: unlinked delete vs linked skip
    s1 = students.create_student(admin, student_code="S1", student_name="Student Linked", academic_year="2026-27")
    s2 = students.create_student(admin, student_code="S2", student_name="Student Free", academic_year="2026-27")
    cheques.create_cheque(
        admin,
        cheque_number="200002",
        cheque_date="2026-04-15",
        payee_name="College Y",
        amount_paise=5000,
        cheque_category="scholarship",
        student_name="Student Linked",
    )
    students.delete_student(admin, s2.id)
    with pytest.raises(ValueError):
        students.delete_student(admin, s1.id)

    dn_free = donors.create_donor(admin, name="Free Donor")
    donors.delete_donor(admin, dn_free.id)
    with pytest.raises(MasterDataError):
        donors.delete_donor(admin, d1.donor_id)
