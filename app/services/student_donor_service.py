"""Phase 12.4: Student Master, Academic-Year Progression & Donor Master Services."""

from __future__ import annotations

import csv
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from app.core.permissions import PERM_DATA_WRITE, PERM_SETTINGS_MANAGE, AuthenticatedUser
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService


class MasterDataError(ValueError):
    """Raised on invalid student/donor master operations."""


@dataclass(frozen=True)
class StudentRecord:
    id: int
    student_code: str
    student_name: str
    school_college: str
    class_year: str
    qualification_course: str
    group_name: str
    institution_name: str
    cheque_payee_name: str
    academic_year: str
    course_duration_years: int
    years_completed: int
    last_promoted_ay: str | None
    status: str


@dataclass(frozen=True)
class DonorRecord:
    id: int
    donor_serial: str
    name: str
    is_active: bool
    total_paise: int
    donation_count: int


class StudentMasterService:
    """CRUD, Academic-Year Progression, and CSV Import/Export for Student Master."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    def update_student(
        self,
        actor: AuthenticatedUser,
        student_id: int,
        *,
        student_code: str,
        student_name: str,
        class_year: str = "",
        institution_name: str = "",
        cheque_payee_name: str = "",
    ) -> StudentRecord:
        actor.require_permission(PERM_DATA_WRITE)
        code = student_code.strip()
        name = student_name.strip()
        if not code or not name:
            raise MasterDataError("Student Code and Student Name are required.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            dup = session.execute(
                text("SELECT id FROM student_masters WHERE LOWER(student_code) = LOWER(:code) AND id != :id;"),
                {"code": code, "id": int(student_id)},
            ).fetchone()
            if dup is not None:
                raise MasterDataError(f"Student Code '{code}' already exists.")
            session.execute(
                text(
                    "UPDATE student_masters SET "
                    "student_code = :code, student_name = :name, class_year = :cy, "
                    "institution_name = :inst, cheque_payee_name = :payee, updated_at = :now "
                    "WHERE id = :id;"
                ),
                {
                    "code": code,
                    "name": name,
                    "cy": class_year.strip(),
                    "inst": institution_name.strip(),
                    "payee": cheque_payee_name.strip(),
                    "now": now,
                    "id": int(student_id),
                },
            )
        self.audit.log(
            actor_user_id=actor.id,
            actor_username=actor.username,
            action="student_updated",
            entity_type="student_master",
            entity_id=str(student_id),
            details={"student_code": code, "student_name": name},
        )
        return self.get_student(actor, student_id)

    def create_student(
        self,
        actor: AuthenticatedUser,
        *,
        student_code: str,
        student_name: str,
        school_college: str = "",
        class_year: str = "",
        qualification_course: str = "",
        group_name: str = "",
        institution_name: str = "",
        cheque_payee_name: str = "",
        academic_year: str = "2026-27",
        course_duration_years: int = 3,
        status: str = "active",
    ) -> StudentRecord:
        actor.require_permission(PERM_DATA_WRITE)
        code = student_code.strip()
        name = student_name.strip()
        if not code or not name:
            raise MasterDataError("Student ID and Student Name are required.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO student_masters "
                    "(student_code, student_name, school_college, class_year, qualification_course, "
                    " group_name, institution_name, cheque_payee_name, academic_year, "
                    " course_duration_years, years_completed, status, created_at, updated_at) "
                    "VALUES (:code, :name, :sc, :cy, :qc, :gn, :inst, :payee, :ay, :dur, 0, :st, :now, :now);"
                ),
                {
                    "code": code,
                    "name": name,
                    "sc": school_college.strip(),
                    "cy": class_year.strip(),
                    "qc": qualification_course.strip(),
                    "gn": group_name.strip(),
                    "inst": institution_name.strip(),
                    "payee": cheque_payee_name.strip(),
                    "ay": academic_year.strip(),
                    "dur": max(1, int(course_duration_years)),
                    "st": status,
                    "now": now,
                },
            )
            sid = int(
                session.execute(
                    text("SELECT id FROM student_masters WHERE student_code = :code;"),
                    {"code": code},
                ).scalar_one()
            )
            session.execute(
                text(
                    "INSERT INTO student_academic_history "
                    "(student_id, academic_year, class_year, school_college, institution_name, action, recorded_at, recorded_by) "
                    "VALUES (:sid, :ay, :cy, :sc, :inst, 'created', :now, :uid);"
                ),
                {
                    "sid": sid,
                    "ay": academic_year.strip(),
                    "cy": class_year.strip(),
                    "sc": school_college.strip(),
                    "inst": institution_name.strip(),
                    "now": now,
                    "uid": actor.id,
                },
            )
        return self.get_student(sid)

    def get_student(self, student_id: int) -> StudentRecord:
        with self.db.session_scope() as session:
            r = session.execute(
                text(
                    "SELECT id, student_code, student_name, school_college, class_year, qualification_course, "
                    "       group_name, institution_name, cheque_payee_name, academic_year, "
                    "       course_duration_years, years_completed, last_promoted_ay, status "
                    "FROM student_masters WHERE id = :id;"
                ),
                {"id": student_id},
            ).fetchone()
        if r is None:
            raise MasterDataError(f"Student {student_id} not found.")
        return StudentRecord(
            id=int(r[0]),
            student_code=str(r[1]),
            student_name=str(r[2]),
            school_college=str(r[3]),
            class_year=str(r[4]),
            qualification_course=str(r[5]),
            group_name=str(r[6]),
            institution_name=str(r[7]),
            cheque_payee_name=str(r[8]),
            academic_year=str(r[9]),
            course_duration_years=int(r[10]),
            years_completed=int(r[11]),
            last_promoted_ay=str(r[12]) if r[12] else None,
            status=str(r[13]),
        )

    def list_students(self, *, query: str = "", status: str | None = None) -> list[StudentRecord]:
        clauses: list[str] = []
        params: dict[str, object] = {}
        if query.strip():
            clauses.append("(LOWER(student_name) LIKE :q OR LOWER(student_code) LIKE :q OR LOWER(cheque_payee_name) LIKE :q)")
            params["q"] = f"%{query.strip().lower()}%"
        if status and status != "ALL":
            clauses.append("status = :st")
            params["st"] = status
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT id, student_code, student_name, school_college, class_year, qualification_course, "
                    "       group_name, institution_name, cheque_payee_name, academic_year, "
                    "       course_duration_years, years_completed, last_promoted_ay, status "
                    f"FROM student_masters {where} ORDER BY student_name ASC;"
                ),
                params,
            ).fetchall()
        return [
            StudentRecord(
                id=int(r[0]),
                student_code=str(r[1]),
                student_name=str(r[2]),
                school_college=str(r[3]),
                class_year=str(r[4]),
                qualification_course=str(r[5]),
                group_name=str(r[6]),
                institution_name=str(r[7]),
                cheque_payee_name=str(r[8]),
                academic_year=str(r[9]),
                course_duration_years=int(r[10]),
                years_completed=int(r[11]),
                last_promoted_ay=str(r[12]) if r[12] else None,
                status=str(r[13]),
            )
            for r in rows
        ]

    def promote_student(self, actor: AuthenticatedUser, student_id: int, target_ay: str) -> StudentRecord:
        actor.require_permission(PERM_DATA_WRITE)
        s = self.get_student(student_id)
        if s.last_promoted_ay == target_ay:
            raise MasterDataError(f"Student {s.student_code} already promoted for academic year {target_ay}.")
        new_years = s.years_completed + 1
        new_status = s.status
        cy_upper = s.class_year.strip().upper()
        if cy_upper in ("XII", "12", "CLASS XII", "12TH"):
            new_status = "awaiting_admission"
        elif new_years >= s.course_duration_years:
            new_status = "completed_archived"

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "UPDATE student_masters "
                    "SET academic_year = :ay, years_completed = :yc, last_promoted_ay = :ay, "
                    "    status = :st, updated_at = :now "
                    "WHERE id = :id;"
                ),
                {"ay": target_ay, "yc": new_years, "st": new_status, "now": now, "id": student_id},
            )
            session.execute(
                text(
                    "INSERT INTO student_academic_history "
                    "(student_id, academic_year, class_year, school_college, institution_name, action, recorded_at, recorded_by) "
                    "VALUES (:sid, :ay, :cy, :sc, :inst, :act, :now, :uid);"
                ),
                {
                    "sid": student_id,
                    "ay": target_ay,
                    "cy": s.class_year,
                    "sc": s.school_college,
                    "inst": s.institution_name,
                    "act": f"promoted->{new_status}",
                    "now": now,
                    "uid": actor.id,
                },
            )
        return self.get_student(student_id)

    def set_status(self, actor: AuthenticatedUser, student_id: int, status: str) -> StudentRecord:
        actor.require_permission(PERM_DATA_WRITE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text("UPDATE student_masters SET status = :st, updated_at = :now WHERE id = :id;"),
                {"st": status, "now": now, "id": student_id},
            )
        return self.get_student(student_id)

    def export_students_csv(self, dest: Path) -> int:
        students = self.list_students()
        with dest.open("w", newline="", encoding="utf-8") as fh:
            writer = csv.writer(fh)
            writer.writerow(["student_code", "student_name", "class_year", "school_college", "cheque_payee_name", "academic_year", "status"])
            for s in students:
                writer.writerow([s.student_code, s.student_name, s.class_year, s.school_college, s.cheque_payee_name, s.academic_year, s.status])
        return len(students)

    def archive_student(self, actor: AuthenticatedUser, student_id: int) -> StudentRecord:
        return self.set_status(actor, student_id, "completed_archived")

    def delete_student(self, actor: AuthenticatedUser, student_id: int) -> None:
        actor.require_permission(PERM_DATA_WRITE)
        with self.db.session_scope() as session:
            st = session.execute(
                text("SELECT student_name FROM student_masters WHERE id = :id;"),
                {"id": student_id},
            ).fetchone()
            if st is None:
                raise ValueError(f"Student #{student_id} not found.")
            linked_chq = session.execute(
                text("SELECT COUNT(*) FROM cheques WHERE student_name = :nm;"),
                {"nm": str(st[0])},
            ).scalar_one()
            if linked_chq and int(linked_chq) > 0:
                raise ValueError("Cannot delete student linked to existing cheques.")
            session.execute(text("DELETE FROM student_academic_history WHERE student_id = :id;"), {"id": student_id})
            session.execute(text("DELETE FROM student_masters WHERE id = :id;"), {"id": student_id})

    def get_student_history(self, student_id: int) -> list[dict[str, str]]:
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT academic_year, class_year, school_college, recorded_at "
                    "FROM student_academic_history WHERE student_id = :sid ORDER BY id ASC;"
                ),
                {"sid": student_id},
            ).fetchall()
        return [
            {
                "academic_year": str(r[0]),
                "class_year": str(r[1]),
                "school_college": str(r[2]),
                "recorded_at": str(r[3]),
            }
            for r in rows
        ]

    def import_students_csv(self, actor: AuthenticatedUser, src: Path) -> int:
        actor.require_permission(PERM_DATA_WRITE)
        count = 0
        with src.open("r", newline="", encoding="utf-8-sig") as fh:
            reader = csv.DictReader(fh)
            for idx, row in enumerate(reader, start=1):
                name = (row.get("student_name") or "").strip()
                if not name:
                    continue
                code = (row.get("student_code") or "").strip() or f"STU-{idx:04d}"
                self.create_student(
                    actor,
                    student_code=code,
                    student_name=name,
                    class_year=(row.get("class_year") or "").strip(),
                    school_college=(row.get("school_college") or "").strip(),
                    cheque_payee_name=(row.get("cheque_payee_name") or "").strip(),
                    academic_year=(row.get("academic_year") or "2026-27").strip(),
                )
                count += 1
        return count


class DonorMasterService:
    """Donor Master CRUD, Duplicate Merging, and History."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    def create_donor(self, actor: AuthenticatedUser, *, name: str, donor_serial: str = "") -> DonorRecord:
        actor.require_permission(PERM_DATA_WRITE)
        clean = name.strip()
        if not clean:
            raise MasterDataError("Donor name is required.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            res = session.execute(
                text(
                    "INSERT INTO donors (donor_name, donor_serial, created_at, updated_at) "
                    "VALUES (:name, :ser, :now, :now);"
                ),
                {"name": clean, "ser": donor_serial.strip() or None, "now": now},
            )
            did = int(res.lastrowid)
        return self.get_donor(did)

    def get_donor(self, donor_id: int) -> DonorRecord:
        with self.db.session_scope() as session:
            r = session.execute(
                text(
                    "SELECT d.id, COALESCE(d.donor_serial, ''), d.donor_name, "
                    "       (d.donor_name NOT LIKE '[MERGED] %'), "
                    "       COALESCE(SUM(dn.amount_paise), 0), COUNT(dn.id) "
                    "FROM donors d "
                    "LEFT JOIN donations dn ON dn.donor_id = d.id AND dn.status = 'active' "
                    "WHERE d.id = :id GROUP BY d.id;"
                ),
                {"id": donor_id},
            ).fetchone()
        if r is None:
            raise MasterDataError(f"Donor {donor_id} not found.")
        return DonorRecord(
            id=int(r[0]),
            donor_serial=str(r[1]),
            name=str(r[2]),
            is_active=bool(r[3]),
            total_paise=int(r[4]),
            donation_count=int(r[5]),
        )

    def list_donors(self, *, query: str = "", active_only: bool = False) -> list[DonorRecord]:
        clauses: list[str] = []
        params: dict[str, object] = {}
        if query.strip():
            clauses.append("(LOWER(d.donor_name) LIKE :q OR LOWER(COALESCE(d.donor_serial, '')) LIKE :q)")
            params["q"] = f"%{query.strip().lower()}%"
        if active_only:
            clauses.append("d.donor_name NOT LIKE '[MERGED] %'")
        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT d.id, COALESCE(d.donor_serial, ''), d.donor_name, "
                    "       (d.donor_name NOT LIKE '[MERGED] %'), "
                    "       COALESCE(SUM(dn.amount_paise), 0), COUNT(dn.id) "
                    "FROM donors d "
                    "LEFT JOIN donations dn ON dn.donor_id = d.id AND dn.status = 'active' "
                    f"{where} GROUP BY d.id ORDER BY d.donor_name ASC;"
                ),
                params,
            ).fetchall()
        return [
            DonorRecord(
                id=int(r[0]),
                donor_serial=str(r[1]),
                name=str(r[2]),
                is_active=bool(r[3]),
                total_paise=int(r[4]),
                donation_count=int(r[5]),
            )
            for r in rows
        ]

    def merge_donors(self, actor: AuthenticatedUser, *, source_id: int, target_id: int) -> DonorRecord:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        if source_id == target_id:
            raise MasterDataError("Source and target donor cannot be the same.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text("UPDATE donations SET donor_id = :tgt WHERE donor_id = :src;"),
                {"tgt": target_id, "src": source_id},
            )
            session.execute(
                text("UPDATE donors SET donor_name = '[MERGED] ' || donor_name, updated_at = :now WHERE id = :src;"),
                {"now": now, "src": source_id},
            )
        self.audit.log_event(
            action="donor_merged",
            user_id=actor.id,
            entity_type="donor",
            entity_id=target_id,
            details={"source_donor_id": source_id, "target_donor_id": target_id},
        )
        return self.get_donor(target_id)

    def set_donor_active(self, actor: AuthenticatedUser, donor_id: int, is_active: bool) -> DonorRecord:
        actor.require_permission(PERM_DATA_WRITE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT donor_name FROM donors WHERE id = :id;"),
                {"id": donor_id},
            ).fetchone()
            if row is None:
                raise MasterDataError(f"Donor #{donor_id} not found.")
            name = str(row[0])
            if is_active and name.startswith("[INACTIVE] "):
                new_name = name[len("[INACTIVE] ") :]
            elif not is_active and not name.startswith("[INACTIVE] "):
                new_name = f"[INACTIVE] {name}"
            else:
                new_name = name
            session.execute(
                text("UPDATE donors SET donor_name = :n, updated_at = :now WHERE id = :id;"),
                {"n": new_name, "now": now, "id": donor_id},
            )
        return self.get_donor(donor_id)

    def delete_donor(self, actor: AuthenticatedUser, donor_id: int) -> None:
        actor.require_permission(PERM_DATA_WRITE)
        with self.db.session_scope() as session:
            cnt = session.execute(
                text("SELECT COUNT(*) FROM donations WHERE donor_id = :id;"),
                {"id": donor_id},
            ).scalar_one()
            if cnt and int(cnt) > 0:
                raise MasterDataError("Cannot delete donor linked to existing donations.")
            session.execute(text("DELETE FROM donors WHERE id = :id;"), {"id": donor_id})
