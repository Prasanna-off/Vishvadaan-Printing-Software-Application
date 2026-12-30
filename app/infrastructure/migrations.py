"""Controlled SQLite schema version tracking and baseline migration runner.

Applies schema changes incrementally without deleting or recreating existing databases.
"""

from __future__ import annotations

import logging
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import Engine

from app.core.paths import get_schema_sql_path

logger = logging.getLogger("vishvadaan.migrations")


@dataclass(frozen=True)
class Migration:
    """Represents a single versioned database migration step."""

    version: int
    description: str
    sql_path: Path | None = None
    sql: str | None = None

    def load_sql(self) -> str:
        if self.sql is not None:
            return self.sql
        if self.sql_path is None:
            raise ValueError(f"Migration v{self.version} has no SQL source.")
        return self.sql_path.read_text(encoding="utf-8")


def get_default_migrations() -> list[Migration]:
    """Return ordered database migrations for Vishvadaan Printing Software."""
    return [
        Migration(
            version=1,
            description="Baseline Vishvadaan Printing schema (database/schema.sql)",
            sql_path=get_schema_sql_path(),
        ),
        Migration(
            version=2,
            description="Phase 2: user_permissions and backup_history tables",
            sql="""
            CREATE TABLE IF NOT EXISTS user_permissions (
                user_id INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                permission_key TEXT NOT NULL,
                PRIMARY KEY (user_id, permission_key)
            );

            CREATE TABLE IF NOT EXISTS backup_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                file_path TEXT NOT NULL,
                file_name TEXT NOT NULL,
                size_bytes INTEGER NOT NULL DEFAULT 0,
                sha256_hash TEXT,
                backup_type TEXT NOT NULL DEFAULT 'manual'
                    CHECK (backup_type IN ('manual','pre_restore_safety')),
                status TEXT NOT NULL DEFAULT 'verified'
                    CHECK (status IN ('verified','failed')),
                notes TEXT,
                created_by INTEGER REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_backup_history_created
                ON backup_history(created_at);
            """,
        ),
        Migration(
            version=3,
            description="Phase 3: template activation, audit metadata, and extended field properties",
            sql="""
            ALTER TABLE print_templates ADD COLUMN is_active INTEGER NOT NULL DEFAULT 0 CHECK (is_active IN (0,1));
            ALTER TABLE print_templates ADD COLUMN notes TEXT;
            ALTER TABLE print_templates ADD COLUMN created_by INTEGER REFERENCES users(id);
            ALTER TABLE print_templates ADD COLUMN updated_by INTEGER REFERENCES users(id);
            ALTER TABLE print_templates ADD COLUMN updated_at TEXT;
            ALTER TABLE print_templates ADD COLUMN approved_by INTEGER REFERENCES users(id);

            ALTER TABLE template_fields ADD COLUMN display_label TEXT;
            ALTER TABLE template_fields ADD COLUMN field_type TEXT NOT NULL DEFAULT 'data' CHECK (field_type IN ('data','static_text'));
            ALTER TABLE template_fields ADD COLUMN is_italic INTEGER NOT NULL DEFAULT 0 CHECK (is_italic IN (0,1));
            ALTER TABLE template_fields ADD COLUMN sample_text TEXT;
            ALTER TABLE template_fields ADD COLUMN format_pattern TEXT;
            ALTER TABLE template_fields ADD COLUMN z_order INTEGER NOT NULL DEFAULT 0;

            CREATE INDEX IF NOT EXISTS idx_print_templates_type_active
                ON print_templates(template_type, is_active);
            """,
        ),
        Migration(
            version=4,
            description="Phase 3 corrections + Phase 4: stationery formats, rotation, printer profiles, calibration & print history",
            sql="""
            ALTER TABLE print_templates ADD COLUMN stationery_format TEXT NOT NULL DEFAULT 'shared_voucher';
            ALTER TABLE print_templates ADD COLUMN layout_side TEXT NOT NULL DEFAULT 'single';

            UPDATE print_templates SET stationery_format = 'donation_receipt', layout_side = 'single'
                WHERE template_type = 'donation_receipt';
            UPDATE print_templates SET stationery_format = 'shared_voucher', layout_side = 'single'
                WHERE template_type IN ('payment_voucher', 'receipt_voucher');
            UPDATE print_templates SET stationery_format = 'cheque', layout_side = 'front'
                WHERE template_type = 'cheque_front';
            UPDATE print_templates SET stationery_format = 'cheque', layout_side = 'reverse'
                WHERE template_type = 'cheque_back';

            ALTER TABLE template_fields ADD COLUMN rotation_deg INTEGER NOT NULL DEFAULT 0 CHECK (rotation_deg IN (0,90,180,270));
            ALTER TABLE template_fields ADD COLUMN visibility_condition TEXT NOT NULL DEFAULT 'always';

            ALTER TABLE printer_profiles ADD COLUMN profile_name TEXT;
            ALTER TABLE printer_profiles ADD COLUMN custom_paper_supported INTEGER NOT NULL DEFAULT 0 CHECK (custom_paper_supported IN (0,1));
            ALTER TABLE printer_profiles ADD COLUMN orientation TEXT NOT NULL DEFAULT 'landscape';
            ALTER TABLE printer_profiles ADD COLUMN paper_tray TEXT;
            ALTER TABLE printer_profiles ADD COLUMN dpi INTEGER;
            ALTER TABLE printer_profiles ADD COLUMN duplex_preference TEXT NOT NULL DEFAULT 'none';
            ALTER TABLE printer_profiles ADD COLUMN is_default INTEGER NOT NULL DEFAULT 0 CHECK (is_default IN (0,1));
            ALTER TABLE printer_profiles ADD COLUMN calibration_status TEXT NOT NULL DEFAULT 'uncalibrated' CHECK (calibration_status IN ('uncalibrated','in_progress','approved'));
            ALTER TABLE printer_profiles ADD COLUMN calibration_approved_by INTEGER REFERENCES users(id);
            ALTER TABLE printer_profiles ADD COLUMN notes TEXT;
            UPDATE printer_profiles SET profile_name = printer_name WHERE profile_name IS NULL;

            CREATE TABLE IF NOT EXISTS template_printer_offsets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_profile_id INTEGER NOT NULL REFERENCES printer_profiles(id) ON DELETE CASCADE,
                template_type TEXT NOT NULL,
                x_offset_mm REAL NOT NULL DEFAULT 0,
                y_offset_mm REAL NOT NULL DEFAULT 0,
                calibration_status TEXT NOT NULL DEFAULT 'uncalibrated' CHECK (calibration_status IN ('uncalibrated','in_progress','approved')),
                approved_at TEXT,
                approved_by INTEGER REFERENCES users(id),
                updated_at TEXT,
                UNIQUE(printer_profile_id, template_type)
            );

            CREATE TABLE IF NOT EXISTS calibration_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                printer_profile_id INTEGER NOT NULL REFERENCES printer_profiles(id) ON DELETE CASCADE,
                template_id INTEGER REFERENCES print_templates(id) ON DELETE SET NULL,
                template_type TEXT NOT NULL,
                global_x_offset_mm REAL NOT NULL DEFAULT 0,
                global_y_offset_mm REAL NOT NULL DEFAULT 0,
                template_x_offset_mm REAL NOT NULL DEFAULT 0,
                template_y_offset_mm REAL NOT NULL DEFAULT 0,
                measured_x_correction_mm REAL,
                measured_y_correction_mm REAL,
                status TEXT NOT NULL CHECK (status IN ('test_printed','adjusted','approved')),
                notes TEXT,
                performed_by INTEGER REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_calibration_history_printer
                ON calibration_history(printer_profile_id, created_at);

            ALTER TABLE print_jobs ADD COLUMN print_mode TEXT NOT NULL DEFAULT 'production';
            ALTER TABLE print_jobs ADD COLUMN document_category TEXT;
            ALTER TABLE print_jobs ADD COLUMN template_version INTEGER;
            ALTER TABLE print_jobs ADD COLUMN printer_name TEXT;
            ALTER TABLE print_jobs ADD COLUMN status_note TEXT;
            """,
        ),
        Migration(
            version=5,
            description="Phase 5: scan rotation, extended donation fields, import staging & indexes",
            sql="""
            ALTER TABLE print_templates ADD COLUMN scan_rotation_deg INTEGER NOT NULL DEFAULT 0 CHECK (scan_rotation_deg IN (0,90,180,270));

            ALTER TABLE donations ADD COLUMN payment_method TEXT;
            ALTER TABLE donations ADD COLUMN cheque_number TEXT;
            ALTER TABLE donations ADD COLUMN bank_name TEXT;
            ALTER TABLE donations ADD COLUMN description TEXT;
            ALTER TABLE donations ADD COLUMN import_batch_id INTEGER REFERENCES import_batches(id);
            ALTER TABLE donations ADD COLUMN source_type TEXT NOT NULL DEFAULT 'manual' CHECK (source_type IN ('manual','csv_import'));
            ALTER TABLE donations ADD COLUMN receipt_print_status TEXT NOT NULL DEFAULT 'pending' CHECK (receipt_print_status IN ('pending','submitted','confirmed'));
            ALTER TABLE donations ADD COLUMN last_printed_at TEXT;
            ALTER TABLE donations ADD COLUMN print_count INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE donations ADD COLUMN void_reason TEXT;
            ALTER TABLE donations ADD COLUMN voided_at TEXT;
            ALTER TABLE donations ADD COLUMN voided_by INTEGER REFERENCES users(id);

            UPDATE donations SET payment_method = payment_mode WHERE payment_method IS NULL;

            ALTER TABLE import_batches ADD COLUMN imported_by INTEGER REFERENCES users(id);
            ALTER TABLE import_batches ADD COLUMN file_sha256 TEXT;
            ALTER TABLE import_batches ADD COLUMN column_mapping_json TEXT;
            ALTER TABLE import_batches ADD COLUMN notes TEXT;

            CREATE TABLE IF NOT EXISTS donation_import_rows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
                row_number INTEGER NOT NULL,
                raw_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('accepted','rejected','duplicate','excluded')),
                error_message TEXT,
                donation_id INTEGER REFERENCES donations(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_donations_donor ON donations(donor_id);
            CREATE INDEX IF NOT EXISTS idx_donations_payment_mode ON donations(payment_mode);
            CREATE INDEX IF NOT EXISTS idx_donations_payment_ref ON donations(payment_reference);
            CREATE INDEX IF NOT EXISTS idx_donations_status ON donations(status);
            CREATE INDEX IF NOT EXISTS idx_donations_import_batch ON donations(import_batch_id);
            CREATE INDEX IF NOT EXISTS idx_donation_import_rows_batch ON donation_import_rows(batch_id);
            """,
        ),
        Migration(
            version=6,
            description="Phase 6: cheque book tracking, extended cheque fields, lifecycle & CSV import staging",
            sql="""
            ALTER TABLE cheque_books ADD COLUMN low_leaf_threshold INTEGER NOT NULL DEFAULT 5;
            ALTER TABLE cheque_books ADD COLUMN status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','exhausted','closed'));
            ALTER TABLE cheque_books ADD COLUMN notes TEXT;

            ALTER TABLE cheques ADD COLUMN bank_name TEXT;
            ALTER TABLE cheques ADD COLUMN account_label TEXT;
            ALTER TABLE cheques ADD COLUMN cheque_category TEXT;
            ALTER TABLE cheques ADD COLUMN student_name TEXT;
            ALTER TABLE cheques ADD COLUMN class_name TEXT;
            ALTER TABLE cheques ADD COLUMN fee_term TEXT;
            ALTER TABLE cheques ADD COLUMN remarks TEXT;
            ALTER TABLE cheques ADD COLUMN voucher_ref TEXT;
            ALTER TABLE cheques ADD COLUMN lifecycle_status TEXT NOT NULL DEFAULT 'draft' CHECK (lifecycle_status IN ('draft','ready','printed','reprinted','cancelled'));
            ALTER TABLE cheques ADD COLUMN print_count_front INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE cheques ADD COLUMN print_count_back INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE cheques ADD COLUMN last_printed_front_at TEXT;
            ALTER TABLE cheques ADD COLUMN last_printed_back_at TEXT;
            ALTER TABLE cheques ADD COLUMN cancel_reason TEXT;
            ALTER TABLE cheques ADD COLUMN cancelled_at TEXT;
            ALTER TABLE cheques ADD COLUMN cancelled_by INTEGER REFERENCES users(id);
            ALTER TABLE cheques ADD COLUMN import_batch_id INTEGER REFERENCES import_batches(id);
            ALTER TABLE cheques ADD COLUMN source_type TEXT NOT NULL DEFAULT 'manual' CHECK (source_type IN ('manual','csv_import'));
            ALTER TABLE cheques ADD COLUMN updated_at TEXT;

            UPDATE cheques SET cheque_category = payment_type WHERE cheque_category IS NULL;

            CREATE TABLE IF NOT EXISTS cheque_import_rows (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                batch_id INTEGER NOT NULL REFERENCES import_batches(id) ON DELETE CASCADE,
                row_number INTEGER NOT NULL,
                raw_json TEXT NOT NULL,
                status TEXT NOT NULL CHECK (status IN ('accepted','rejected','duplicate','excluded')),
                error_message TEXT,
                cheque_id INTEGER REFERENCES cheques(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
            );

            CREATE INDEX IF NOT EXISTS idx_cheques_number ON cheques(cheque_number);
            CREATE INDEX IF NOT EXISTS idx_cheques_category ON cheques(cheque_category);
            CREATE INDEX IF NOT EXISTS idx_cheques_lifecycle ON cheques(lifecycle_status);
            CREATE INDEX IF NOT EXISTS idx_cheques_book ON cheques(cheque_book_id);
            CREATE INDEX IF NOT EXISTS idx_cheque_import_rows_batch ON cheque_import_rows(batch_id);
            """,
        ),
        Migration(
            version=7,
            description="Normalize custom static_text payee and cheque date digit fields to dynamic data keys",
            sql="""
            UPDATE template_fields
            SET field_key = 'payee',
                field_type = 'data',
                display_label = 'Payee / Paid To'
            WHERE template_id IN (
                SELECT id FROM print_templates WHERE template_type IN ('payment_voucher', 'cheque_front')
            )
              AND field_type = 'static_text'
              AND LOWER(TRIM(COALESCE(sample_text, ''))) = 'paid to'
              AND NOT EXISTS (
                  SELECT 1 FROM template_fields tf2
                  WHERE tf2.template_id = template_fields.template_id
                    AND tf2.field_key = 'payee'
              );

            UPDATE template_fields
            SET field_key = 'date_' || LOWER(TRIM(sample_text)),
                field_type = 'data',
                display_label = 'Date ' || UPPER(TRIM(sample_text)),
                horizontal_alignment = 'center',
                vertical_alignment = 'middle'
            WHERE template_id IN (
                SELECT id FROM print_templates WHERE template_type = 'cheque_front'
            )
              AND field_type = 'static_text'
              AND UPPER(TRIM(COALESCE(sample_text, ''))) IN ('D1', 'D2', 'M1', 'M2', 'Y1', 'Y2', 'Y3', 'Y4')
              AND NOT EXISTS (
                  SELECT 1 FROM template_fields tf2
                  WHERE tf2.template_id = template_fields.template_id
                    AND tf2.field_key = 'date_' || LOWER(TRIM(template_fields.sample_text))
              );
            """,
        ),
        Migration(
            version=8,
            description="Phase 12.1: Add A4 paper alignment settings to template_printer_offsets",
            sql="""
            ALTER TABLE template_printer_offsets ADD COLUMN paper_mode TEXT NOT NULL DEFAULT 'stationery';
            ALTER TABLE template_printer_offsets ADD COLUMN a4_h_align TEXT NOT NULL DEFAULT 'left';
            ALTER TABLE template_printer_offsets ADD COLUMN a4_v_align TEXT NOT NULL DEFAULT 'top';
            ALTER TABLE template_printer_offsets ADD COLUMN a4_margin_left_mm REAL NOT NULL DEFAULT 0.0;
            ALTER TABLE template_printer_offsets ADD COLUMN a4_margin_right_mm REAL NOT NULL DEFAULT 0.0;
            ALTER TABLE template_printer_offsets ADD COLUMN a4_margin_top_mm REAL NOT NULL DEFAULT 0.0;
            ALTER TABLE template_printer_offsets ADD COLUMN a4_margin_bottom_mm REAL NOT NULL DEFAULT 0.0;
            ALTER TABLE template_printer_offsets ADD COLUMN a4_orientation TEXT NOT NULL DEFAULT 'portrait';
            ALTER TABLE template_printer_offsets ADD COLUMN a4_rotation_deg INTEGER NOT NULL DEFAULT 0;
            """,
        ),
        Migration(
            version=9,
            description="Phase 12.2: Financial years, accounting classifications, and accounting transactions",
            sql="""
            CREATE TABLE IF NOT EXISTS financial_years (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                fy_label TEXT NOT NULL UNIQUE,
                start_date TEXT NOT NULL,
                end_date TEXT NOT NULL,
                is_locked INTEGER NOT NULL DEFAULT 0,
                opening_cash_paise INTEGER NOT NULL DEFAULT 0,
                opening_bank_paise INTEGER NOT NULL DEFAULT 0,
                closed_at TEXT,
                closed_by INTEGER REFERENCES users(id),
                reopened_at TEXT,
                reopened_by INTEGER REFERENCES users(id),
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS accounting_heads (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                category TEXT NOT NULL CHECK(category IN ('income', 'expense', 'contra', 'fd')),
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS transaction_type_codes (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                code TEXT NOT NULL UNIQUE,
                label TEXT NOT NULL,
                head_id INTEGER REFERENCES accounting_heads(id),
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS description_presets (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                label TEXT NOT NULL UNIQUE,
                head_id INTEGER REFERENCES accounting_heads(id),
                is_active INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS accounting_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                financial_year TEXT NOT NULL,
                tx_date TEXT NOT NULL,
                tx_type TEXT NOT NULL CHECK(tx_type IN ('income', 'expense', 'contra', 'fd_transfer', 'reversal')),
                account TEXT NOT NULL CHECK(account IN ('cash', 'bank', 'both')),
                amount_paise INTEGER NOT NULL CHECK(amount_paise > 0),
                cash_delta_paise INTEGER NOT NULL DEFAULT 0,
                bank_delta_paise INTEGER NOT NULL DEFAULT 0,
                type_code_id INTEGER REFERENCES transaction_type_codes(id),
                head_id INTEGER REFERENCES accounting_heads(id),
                description TEXT NOT NULL DEFAULT '',
                source_type TEXT,
                source_id INTEGER,
                reversal_of_id INTEGER REFERENCES accounting_transactions(id),
                is_reversed INTEGER NOT NULL DEFAULT 0,
                created_by INTEGER REFERENCES users(id),
                created_at TEXT NOT NULL
            );

            CREATE UNIQUE INDEX IF NOT EXISTS idx_acct_tx_source_unique
                ON accounting_transactions(source_type, source_id, tx_type)
                WHERE source_type IS NOT NULL AND source_id IS NOT NULL;
            CREATE INDEX IF NOT EXISTS idx_acct_tx_fy ON accounting_transactions(financial_year);
            CREATE INDEX IF NOT EXISTS idx_acct_tx_date ON accounting_transactions(tx_date);
            """,
        ),
        Migration(
            version=10,
            description="Phase 12.4: Student master, academic history, and donor serial number",
            sql="""
            CREATE TABLE IF NOT EXISTS student_masters (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_code TEXT NOT NULL UNIQUE,
                student_name TEXT NOT NULL,
                school_college TEXT NOT NULL DEFAULT '',
                class_year TEXT NOT NULL DEFAULT '',
                qualification_course TEXT NOT NULL DEFAULT '',
                group_name TEXT NOT NULL DEFAULT '',
                institution_name TEXT NOT NULL DEFAULT '',
                cheque_payee_name TEXT NOT NULL DEFAULT '',
                academic_year TEXT NOT NULL DEFAULT '2026-27',
                course_duration_years INTEGER NOT NULL DEFAULT 3,
                years_completed INTEGER NOT NULL DEFAULT 0,
                last_promoted_ay TEXT,
                status TEXT NOT NULL DEFAULT 'active'
                    CHECK(status IN ('active', 'inactive', 'awaiting_admission', 'completed_archived')),
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            );

            CREATE TABLE IF NOT EXISTS student_academic_history (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                student_id INTEGER NOT NULL REFERENCES student_masters(id) ON DELETE CASCADE,
                academic_year TEXT NOT NULL,
                class_year TEXT NOT NULL DEFAULT '',
                school_college TEXT NOT NULL DEFAULT '',
                institution_name TEXT NOT NULL DEFAULT '',
                action TEXT NOT NULL,
                recorded_at TEXT NOT NULL,
                recorded_by INTEGER REFERENCES users(id)
            );

            CREATE INDEX IF NOT EXISTS idx_student_masters_status ON student_masters(status);
            CREATE INDEX IF NOT EXISTS idx_student_masters_name ON student_masters(student_name);
            ALTER TABLE donors ADD COLUMN donor_serial TEXT;
            """,
        ),
        Migration(
            version=11,
            description="Phase 12.5: Cheque signed/cleared tracking and student links on cheques/vouchers",
            sql="""
            ALTER TABLE cheques ADD COLUMN is_signed INTEGER NOT NULL DEFAULT 0;
            ALTER TABLE cheques ADD COLUMN cleared_date TEXT;
            ALTER TABLE cheques ADD COLUMN student_master_id INTEGER REFERENCES student_masters(id);
            ALTER TABLE vouchers ADD COLUMN student_master_id INTEGER REFERENCES student_masters(id);
            """,
        ),
        Migration(
            version=12,
            description="Bug Fix 02: Expand voucher categories (CONTRA, OTHERS) and add classification/parent link",
            sql="""
            PRAGMA foreign_keys = OFF;
            CREATE TABLE vouchers_new (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                financial_year TEXT NOT NULL,
                category TEXT NOT NULL CHECK (category IN ('BR','CP','BP','CONTRA','OTHERS')),
                sequence_number INTEGER NOT NULL CHECK (sequence_number >= 1),
                voucher_number TEXT NOT NULL UNIQUE,
                voucher_type TEXT NOT NULL CHECK (voucher_type IN ('payment','receipt','contra','reverse')),
                voucher_date TEXT NOT NULL,
                payee_or_source TEXT NOT NULL,
                amount_paise INTEGER NOT NULL CHECK (amount_paise >= 0),
                payment_mode TEXT NOT NULL CHECK (payment_mode IN ('cash','cheque','bank_transfer','dd','other')),
                payment_reference TEXT,
                purpose TEXT,
                expense_head_id INTEGER REFERENCES expense_heads(id),
                cheque_id INTEGER REFERENCES cheques(id),
                status TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active','voided')),
                created_by INTEGER REFERENCES users(id),
                created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                student_master_id INTEGER REFERENCES student_masters(id),
                accounting_classification TEXT,
                parent_voucher_id INTEGER REFERENCES vouchers_new(id),
                UNIQUE(financial_year, category, sequence_number)
            );
            INSERT INTO vouchers_new (
                id, financial_year, category, sequence_number, voucher_number, voucher_type,
                voucher_date, payee_or_source, amount_paise, payment_mode, payment_reference,
                purpose, expense_head_id, cheque_id, status, created_by, created_at, student_master_id
            )
            SELECT
                id, financial_year, category, sequence_number, voucher_number, voucher_type,
                voucher_date, payee_or_source, amount_paise, payment_mode, payment_reference,
                purpose, expense_head_id, cheque_id, status, created_by, created_at, student_master_id
            FROM vouchers;
            DROP TABLE vouchers;
            ALTER TABLE vouchers_new RENAME TO vouchers;
            CREATE INDEX IF NOT EXISTS idx_vouchers_fy ON vouchers(financial_year);
            CREATE INDEX IF NOT EXISTS idx_vouchers_date ON vouchers(voucher_date);
            CREATE INDEX IF NOT EXISTS idx_vouchers_cat ON vouchers(category);
            CREATE TABLE voucher_sequences_new (
                financial_year TEXT NOT NULL,
                category TEXT NOT NULL CHECK (category IN ('BR','CP','BP','CONTRA','OTHERS')),
                next_sequence INTEGER NOT NULL CHECK (next_sequence >= 1),
                PRIMARY KEY (financial_year, category)
            );
            INSERT INTO voucher_sequences_new (financial_year, category, next_sequence)
            SELECT financial_year, category, next_sequence FROM voucher_sequences;
            DROP TABLE voucher_sequences;
            ALTER TABLE voucher_sequences_new RENAME TO voucher_sequences;
            PRAGMA foreign_keys = ON;
            """,
        ),
    ]


def _ensure_schema_version_table(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS schema_version (
            version INTEGER PRIMARY KEY,
            description TEXT NOT NULL,
            applied_at TEXT NOT NULL
        );
        """
    )


def get_current_schema_version(engine: Engine) -> int:
    """Return the highest applied migration version, or 0 if uninitialized."""
    raw_conn = engine.raw_connection()
    try:
        conn = raw_conn.driver_connection
        assert conn is not None
        _ensure_schema_version_table(conn)
        row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version;").fetchone()
        return int(row[0]) if row else 0
    finally:
        raw_conn.close()


def run_migrations(
    engine: Engine,
    migrations: list[Migration] | None = None,
) -> tuple[int, list[int]]:
    """Apply all pending migrations in order.

    Returns ``(current_version, applied_versions)``.
    """
    ordered = sorted(migrations or get_default_migrations(), key=lambda m: m.version)
    applied_now: list[int] = []

    raw_conn = engine.raw_connection()
    try:
        conn = raw_conn.driver_connection
        assert conn is not None
        conn.execute("PRAGMA foreign_keys = ON;")
        _ensure_schema_version_table(conn)
        conn.commit()

        existing = {
            int(row[0]) for row in conn.execute("SELECT version FROM schema_version;").fetchall()
        }

        for migration in ordered:
            if migration.version in existing:
                continue
            sql_script = migration.load_sql()
            applied_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
            logger.info("Applying schema migration v%s: %s", migration.version, migration.description)
            try:
                conn.execute("BEGIN;")
                # executescript implicitly commits in Python sqlite3, so execute statements individually.
                for statement in _split_sql_statements(sql_script):
                    conn.execute(statement)
                conn.execute(
                    "INSERT INTO schema_version (version, description, applied_at) VALUES (?, ?, ?);",
                    (migration.version, migration.description, applied_at),
                )
                conn.commit()
                applied_now.append(migration.version)
            except Exception:
                conn.rollback()
                logger.exception("Migration v%s failed and was rolled back.", migration.version)
                raise

        current_row = conn.execute("SELECT COALESCE(MAX(version), 0) FROM schema_version;").fetchone()
        current_version = int(current_row[0]) if current_row else 0
        return current_version, applied_now
    finally:
        raw_conn.close()


def _split_sql_statements(sql_script: str) -> list[str]:
    """Split a SQL script into complete executable statements."""
    statements: list[str] = []
    buffer: list[str] = []
    for line in sql_script.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buffer.append(line)
        if sqlite3.complete_statement("\n".join(buffer)):
            statement = "\n".join(buffer).strip()
            if statement:
                statements.append(statement)
            buffer.clear()
    remainder = "\n".join(buffer).strip()
    if remainder:
        statements.append(remainder)
    return statements
