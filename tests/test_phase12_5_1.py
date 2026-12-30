"""Phase 12.5.1 integration tests through actual application service workflows."""

from __future__ import annotations

from pathlib import Path

from app.core.config import AppConfig
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.accounting_service import AccountingService
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.cheque_service import ChequeService
from app.services.donation_service import CsvPreview, DonationService, StagedImportRow
from app.services.financial_integration_service import FinancialIntegrationService
from app.services.student_donor_service import StudentMasterService
from app.services.voucher_service import VoucherService


def _setup(tmp_path: Path):
    db = DatabaseManager(tmp_path / "test.db")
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
    return admin, acct, fi, donations, cheques, vouchers, students


def test_donation_lifecycle_atomic_accounting(tmp_path: Path) -> None:
    admin, acct, _fi, donations, _cheques, _vouchers, _students = _setup(tmp_path)

    # Create cash donation -> +100000 paise cash
    d = donations.create_donation(
        admin,
        donor_name="Donor A",
        donation_date="2026-04-10",
        amount_paise=100000,
        payment_method="cash",
    )
    bal = acct.get_balances("2026-27")
    assert bal.cash_delta_paise == 100000
    assert bal.bank_delta_paise == 0

    # Edit donation to bank 150000 paise -> reverses cash 100000, posts bank 150000
    donations.update_donation(
        admin,
        d.id,
        donor_name="Donor A",
        donation_date="2026-04-10",
        amount_paise=150000,
        payment_method="upi",
    )
    bal = acct.get_balances("2026-27")
    assert bal.cash_delta_paise == 0
    assert bal.bank_delta_paise == 150000

    # Void donation -> reverses bank 150000
    donations.void_donation(admin, d.id, reason="Test void")
    bal = acct.get_balances("2026-27")
    assert bal.cash_delta_paise == 0
    assert bal.bank_delta_paise == 0

    # CSV import -> posts imported donation
    staged = [
        StagedImportRow(
            row_number=1,
            raw={"Donor": "Donor B"},
            donor_name="Donor B",
            donation_date="2026-04-11",
            amount_paise=50000,
            payment_method="cash",
            payment_reference="",
            cheque_number="",
            bank_name="",
            purpose="General",
            description="CSV",
            source_record_id="CSV-1",
            status="valid",
        )
    ]
    preview = CsvPreview(
        file_path=tmp_path / "test.csv",
        file_name="test.csv",
        sha256_hash="abc",
        encoding="utf-8",
        headers=["Donor"],
        rows=[{"Donor": "Donor B"}],
        total_rows=1,
    )
    donations.commit_csv_import(admin, preview, {}, staged)
    bal = acct.get_balances("2026-27")
    assert bal.cash_delta_paise == 50000


def test_cheque_and_voucher_no_duplicate_posting(tmp_path: Path) -> None:
    admin, acct, fi, _donations, cheques, vouchers, _students = _setup(tmp_path)

    # Regular cheque -> -20000 bank
    c1 = cheques.create_cheque(
        admin,
        cheque_number="100001",
        cheque_date="2026-04-12",
        payee_name="College A",
        amount_paise=20000,
        cheque_category="scholarship",
    )
    cheques.set_lifecycle_status(admin, c1.id, "issued")
    # Linked BP voucher -> must NOT duplicate bank expense
    vouchers.create_voucher(
        admin,
        category="BP",
        voucher_date="2026-04-12",
        payee_or_source="College A",
        amount_paise=20000,
        payment_mode="cheque",
        cheque_id=c1.id,
    )
    bal = acct.get_balances("2026-27")
    assert bal.bank_delta_paise == -20000
    assert bal.cash_delta_paise == 0

    # Self cheque -> +10000 cash, -10000 bank
    c2 = cheques.create_cheque(
        admin,
        cheque_number="100002",
        cheque_date="2026-04-12",
        payee_name="Self",
        amount_paise=10000,
        cheque_category="self",
    )
    cheques.set_lifecycle_status(admin, c2.id, "issued")
    bal = acct.get_balances("2026-27")
    assert bal.cash_delta_paise == 10000
    assert bal.bank_delta_paise == -30000

    # Clearance & signed controls
    fi.mark_cheque_cleared(admin, cheque_id=c1.id, cleared_date="2026-04-15")
    assert fi.set_cheque_signed_bulk(admin, cheque_ids=[c1.id, c2.id], is_signed=True) == 2

    # Cancel self cheque -> reverses contra
    cheques.cancel_cheque(admin, c2.id, reason="Cancelled self")
    bal = acct.get_balances("2026-27")
    assert bal.cash_delta_paise == 0
    assert bal.bank_delta_paise == -20000

    # Cash voucher create, edit, cancel
    v_cp = vouchers.create_voucher(
        admin,
        category="CP",
        voucher_date="2026-04-13",
        payee_or_source="Stationery",
        amount_paise=5000,
        payment_mode="cash",
    )
    assert acct.get_balances("2026-27").cash_delta_paise == -5000

    vouchers.update_voucher(
        admin,
        v_cp.id,
        voucher_date="2026-04-13",
        payee_or_source="Stationery",
        amount_paise=3000,
        payment_mode="cash",
    )
    assert acct.get_balances("2026-27").cash_delta_paise == -3000

    vouchers.cancel_voucher(admin, v_cp.id, reason="Mistake")
    assert acct.get_balances("2026-27").cash_delta_paise == 0


def test_classification_crud_and_student_import_history_archive(tmp_path: Path) -> None:
    admin, acct, _fi, _donations, _cheques, _vouchers, students = _setup(tmp_path)

    h = acct.create_head(admin, name="Books", category="expense")
    h2 = acct.update_head(admin, h.id, name="Textbooks")
    assert h2.name == "Textbooks"
    tc = acct.create_type_code(admin, code="BK", label="Books", head_id=h.id)
    tc2 = acct.update_type_code(admin, tc.id, label="Textbooks")
    assert tc2.label == "Textbooks"
    acct.delete_type_code(admin, tc.id)
    acct.delete_head(admin, h.id)

    csv_path = tmp_path / "students.csv"
    csv_path.write_text("student_name,class_year,school_college,academic_year\nRavi,10th,Govt High,2026-27\n", encoding="utf-8")
    assert students.import_students_csv(admin, csv_path) == 1
    st = students.list_students(query="Ravi")[0]
    assert len(students.get_student_history(st.id)) == 1
    archived = students.archive_student(admin, st.id)
    assert archived.status == "completed_archived"
