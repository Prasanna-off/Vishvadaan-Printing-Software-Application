"""Targeted Phase 12.4 tests: Student Master, Progression, Donor Master & Merge."""

from __future__ import annotations

from pathlib import Path

import pytest
from PySide6.QtWidgets import QApplication

from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.audit_service import AuditService
from app.services.auth_service import AuthService
from app.services.student_donor_service import (
    DonorMasterService,
    MasterDataError,
    StudentMasterService,
)
from app.ui.students_donors_page import DonorsPage, StudentsPage


def _setup(tmp_path: Path):
    db = DatabaseManager(tmp_path / "p12_4.db")
    run_migrations(db.engine)
    audit = AuditService(db)
    auth = AuthService(db, audit)
    admin = auth.create_initial_admin(username="admin", display_name="Admin", password="Admin@1234")
    students = StudentMasterService(db, audit)
    donors = DonorMasterService(db, audit)
    return db, admin, students, donors


def test_student_crud_promotion_and_export(tmp_path: Path) -> None:
    db, admin, students, _ = _setup(tmp_path)
    try:
        s1 = students.create_student(
            admin,
            student_code="STU001",
            student_name="Karthik R",
            class_year="XII",
            school_college="ABC Higher Secondary",
            cheque_payee_name="ABC Higher Secondary School",
            academic_year="2026-27",
            course_duration_years=1,
        )
        assert s1.student_name != s1.cheque_payee_name

        # Class XII promotion -> awaiting_admission
        promoted = students.promote_student(admin, s1.id, "2027-28")
        assert promoted.status == "awaiting_admission"

        # Duplicate promotion in same academic year blocked
        with pytest.raises(MasterDataError, match="already promoted"):
            students.promote_student(admin, s1.id, "2027-28")

        # Export CSV
        csv_path = tmp_path / "students.csv"
        count = students.export_students_csv(csv_path)
        assert count == 1
        assert "Karthik R" in csv_path.read_text(encoding="utf-8")
    finally:
        db.engine.dispose()


def test_donor_crud_and_merge(tmp_path: Path) -> None:
    db, admin, _, donors = _setup(tmp_path)
    try:
        d1 = donors.create_donor(admin, name="Prasanna P", donor_serial="D-001")
        d2 = donors.create_donor(admin, name="Prasanna", donor_serial="D-002")

        merged = donors.merge_donors(admin, source_id=d2.id, target_id=d1.id)
        assert merged.id == d1.id
        assert donors.get_donor(d2.id).is_active is False
    finally:
        db.engine.dispose()


def test_students_and_donors_pages_render(tmp_path: Path) -> None:
    _app = QApplication.instance() or QApplication([])
    db, admin, students, donors = _setup(tmp_path)
    try:
        sp = StudentsPage(student_service=students, get_current_user=lambda: admin)
        dp = DonorsPage(donor_service=donors, get_current_user=lambda: admin)
        sp.refresh_all()
        dp.refresh_all()
        assert sp.table.columnCount() == 8
        assert dp.table.columnCount() == 6
    finally:
        db.engine.dispose()
