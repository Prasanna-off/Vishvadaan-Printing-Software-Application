"""Phase 12.9: Administrator-only Production Initialization Utility (FY 2027-28 cutover)."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from app.core.permissions import PERM_SETTINGS_MANAGE, AuthenticatedUser
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.audit_service import AuditService


class ProductionInitError(RuntimeError):
    """Raised when production initialization validation or execution fails."""


@dataclass(frozen=True, slots=True)
class ProductionInitResult:
    production_db_path: Path
    backup_path: Path
    retained_students: int
    retained_donors: int
    retained_templates: int
    retained_profiles: int
    retained_heads: int
    retained_type_codes: int
    opening_cash_paise: int
    opening_bank_paise: int


class ProductionInitService:
    """Creates a separate clean production database for FY 2027-28 (1 April 2027)."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    def initialize_production_database(
        self,
        actor: AuthenticatedUser,
        *,
        target_db_path: Path,
        backup_dir: Path,
        opening_cash_paise: int,
        opening_bank_paise: int,
        confirmed: bool,
        fy_label: str = "2027-28",
    ) -> ProductionInitResult:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        if not confirmed:
            raise ProductionInitError("Explicit administrator confirmation is required.")
        if target_db_path.resolve() == self.db.db_path.resolve():
            raise ProductionInitError("Production database path must be separate from the active testing database.")
        if target_db_path.exists():
            raise ProductionInitError(f"Target production database already exists: {target_db_path}")

        backup_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
        backup_path = backup_dir / f"pre_prod_init_{stamp}.db"
        shutil.copy2(self.db.db_path, backup_path)

        target_db_path.parent.mkdir(parents=True, exist_ok=True)
        prod_db = DatabaseManager(target_db_path)
        run_migrations(prod_db.engine)

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as src, prod_db.session_scope() as dst:
            # 1. Retain users & app_settings
            for u in src.execute(text("SELECT id, username, display_name, password_hash, role, is_active, created_at, updated_at FROM users;")).fetchall():
                dst.execute(
                    text("INSERT OR IGNORE INTO users (id, username, display_name, password_hash, role, is_active, created_at, updated_at) VALUES (:id, :u, :d, :p, :r, :a, :c, :up);"),
                    {"id": u[0], "u": u[1], "d": u[2], "p": u[3], "r": u[4], "a": u[5], "c": u[6], "up": u[7]},
                )
            cols = [str(r[1]) for r in src.execute(text("PRAGMA table_info(app_settings);")).fetchall()]
            if cols:
                col_list = ", ".join(cols)
                ph_list = ", ".join(f":{c}" for c in cols)
                for s in src.execute(text(f"SELECT {col_list} FROM app_settings;")).fetchall():
                    dst.execute(
                        text(f"INSERT OR REPLACE INTO app_settings ({col_list}) VALUES ({ph_list});"),
                        dict(zip(cols, s)),
                    )

            # 2. Retain approved Student & Donor masters
            students = src.execute(
                text(
                    "SELECT student_code, student_name, school_college, class_year, qualification_course, "
                    "       group_name, institution_name, cheque_payee_name, academic_year, status, created_at, updated_at "
                    "FROM student_masters WHERE status != 'completed_archived';"
                )
            ).fetchall()
            for st in students:
                dst.execute(
                    text(
                        "INSERT INTO student_masters "
                        "(student_code, student_name, school_college, class_year, qualification_course, "
                        " group_name, institution_name, cheque_payee_name, academic_year, status, created_at, updated_at) "
                        "VALUES (:c, :n, :sc, :cy, :qc, :gn, :inm, :cp, :ay, :st, :ca, :ua);"
                    ),
                    {"c": st[0], "n": st[1], "sc": st[2], "cy": st[3], "qc": st[4], "gn": st[5], "inm": st[6], "cp": st[7], "ay": st[8], "st": st[9], "ca": st[10], "ua": st[11]},
                )

            donors = src.execute(
                text("SELECT donor_serial, donor_name, created_at, updated_at FROM donors WHERE donor_name NOT LIKE '[MERGED] %';")
            ).fetchall()
            for dn in donors:
                dst.execute(
                    text("INSERT INTO donors (donor_serial, donor_name, created_at, updated_at) VALUES (:s, :n, :c, :u);"),
                    {"s": dn[0], "n": dn[1], "c": dn[2], "u": dn[3]},
                )

            # 3. Retain Stationery Templates & Printer Profiles
            def _copy_table(tbl: str) -> int:
                t_cols = [str(r[1]) for r in src.execute(text(f"PRAGMA table_info({tbl});")).fetchall()]
                if not t_cols:
                    return 0
                c_list = ", ".join(t_cols)
                p_list = ", ".join(f":{c}" for c in t_cols)
                rows_data = src.execute(text(f"SELECT {c_list} FROM {tbl};")).fetchall()
                for row in rows_data:
                    dst.execute(
                        text(f"INSERT OR IGNORE INTO {tbl} ({c_list}) VALUES ({p_list});"),
                        dict(zip(t_cols, row)),
                    )
                return len(rows_data)

            n_templates = _copy_table("print_templates")
            _copy_table("template_fields")
            _copy_table("template_printer_offsets")
            _copy_table("user_permissions")
            n_profiles = _copy_table("printer_profiles")

            # 4. Retain Accounting Heads & Transaction Type Codes
            heads = src.execute(text("SELECT id, name, category, is_active, created_at FROM accounting_heads;")).fetchall()
            for h in heads:
                dst.execute(
                    text("INSERT INTO accounting_heads (id, name, category, is_active, created_at) VALUES (:id, :n, :c, :a, :ca);"),
                    {"id": h[0], "n": h[1], "c": h[2], "a": h[3], "ca": h[4]},
                )
            tcodes = src.execute(text("SELECT id, code, label, head_id, is_active, created_at FROM transaction_type_codes;")).fetchall()
            for tc in tcodes:
                dst.execute(
                    text("INSERT INTO transaction_type_codes (id, code, label, head_id, is_active, created_at) VALUES (:id, :c, :l, :h, :a, :ca);"),
                    {"id": tc[0], "c": tc[1], "l": tc[2], "h": tc[3], "a": tc[4], "ca": tc[5]},
                )

            # 5. Initialize clean FY 2027-28 with verified opening balances
            dst.execute(
                text(
                    "INSERT INTO financial_years (fy_label, start_date, end_date, is_locked, opening_cash_paise, opening_bank_paise, created_at) "
                    "VALUES (:fy, '2027-04-01', '2028-03-31', 0, :oc, :ob, :now);"
                ),
                {"fy": fy_label, "oc": int(opening_cash_paise), "ob": int(opening_bank_paise), "now": now},
            )

            # 6. Validate integrity
            integrity = dst.execute(text("PRAGMA integrity_check;")).scalar_one()
            if str(integrity).lower() != "ok":
                raise ProductionInitError(f"Production DB integrity check failed: {integrity}")

        self.audit.log_event(
            action="production_db_initialized",
            user_id=actor.id,
            entity_type="database",
            entity_id=None,
            details={"target": str(target_db_path), "fy": fy_label},
        )
        return ProductionInitResult(
            production_db_path=target_db_path,
            backup_path=backup_path,
            retained_students=len(students),
            retained_donors=len(donors),
            retained_templates=n_templates,
            retained_profiles=n_profiles,
            retained_heads=len(heads),
            retained_type_codes=len(tcodes),
            opening_cash_paise=opening_cash_paise,
            opening_bank_paise=opening_bank_paise,
        )
