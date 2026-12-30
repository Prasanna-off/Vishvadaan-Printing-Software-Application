"""Dedicated Export for Excel Printing service (UTF-8-BOM CSV + reusable profiles).

Uses the existing `export_profiles` and `export_history` tables from `schema.sql`.
Does NOT invent the trust's existing Excel workbook columns — provides configurable
column selection, ordering, and saved profiles until the real workbook sample is supplied.
"""

from __future__ import annotations

import csv
import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.core.permissions import PERM_DATA_READ, PERM_DATA_WRITE, AuthenticatedUser
from app.domain.amount_words import paise_to_words
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService

# Maps UI export types to `export_profiles.document_type` CHECK constraint values.
EXPORT_TYPES: tuple[tuple[str, str], ...] = (
    ("donation_receipt", "Donations (DR)"),
    ("cheque", "Cheques / Scholarship Cheques"),
    ("payment_voucher_cp", "Cash Payment Vouchers (CP)"),
    ("payment_voucher_bp", "Bank Payment Vouchers (BP)"),
)
EXPORT_TYPE_LABELS: dict[str, str] = dict(EXPORT_TYPES)

_UI_TYPE_TO_DB_TYPE: dict[str, str] = {
    "donation_receipt": "donation_receipt",
    "cheque": "cheque",
    "payment_voucher_cp": "payment_voucher",
    "payment_voucher_bp": "payment_voucher",
}

AVAILABLE_EXPORT_FIELDS: dict[str, tuple[tuple[str, str], ...]] = {
    "donation_receipt": (
        ("id", "Record ID"),
        ("donation_date", "Donation Date"),
        ("donor_name", "Donor Name"),
        ("amount", "Amount"),
        ("amount_words", "Amount in Words"),
        ("payment_method", "Payment Method"),
        ("reference", "Cheque / Ref No"),
        ("bank_name", "Bank Name"),
        ("purpose", "Purpose"),
        ("status", "Status"),
    ),
    "cheque": (
        ("id", "Record ID"),
        ("cheque_number", "Cheque Number"),
        ("cheque_date", "Cheque Date"),
        ("payee_name", "Payee Name"),
        ("amount", "Amount"),
        ("amount_words", "Amount in Words"),
        ("cheque_category", "Category"),
        ("crossing", "Crossing"),
        ("bank_name", "Bank Name"),
        ("student_name", "Student Name"),
        ("class_name", "Class"),
        ("fee_term", "Fee Term"),
        ("remarks", "Remarks"),
        ("lifecycle_status", "Status"),
    ),
    "payment_voucher_cp": (
        ("id", "Record ID"),
        ("voucher_number", "Voucher Number"),
        ("voucher_date", "Voucher Date"),
        ("payee_or_source", "Paid To"),
        ("amount", "Amount"),
        ("amount_words", "Amount in Words"),
        ("payment_mode", "Payment Mode"),
        ("purpose", "Description / Purpose"),
        ("status", "Status"),
    ),
    "payment_voucher_bp": (
        ("id", "Record ID"),
        ("voucher_number", "Voucher Number"),
        ("voucher_date", "Voucher Date"),
        ("payee_or_source", "Paid To"),
        ("amount", "Amount"),
        ("amount_words", "Amount in Words"),
        ("payment_mode", "Payment Mode"),
        ("cheque_number", "Linked Cheque No"),
        ("payment_reference", "Bank Reference"),
        ("purpose", "Description / Purpose"),
        ("status", "Status"),
    ),
}


@dataclass(frozen=True)
class ExportColumnMapping:
    source_field: str
    target_heading: str


@dataclass(frozen=True)
class ExportProfile:
    id: int
    profile_name: str
    document_type: str
    columns: list[ExportColumnMapping]
    date_format: str
    amount_format: str
    encoding: str


@dataclass(frozen=True)
class ExportPreviewResult:
    export_type: str
    headers: list[str]
    rows: list[list[str]]
    warnings: list[str]


@dataclass(frozen=True)
class ExportHistoryEntry:
    id: int
    document_type: str
    file_name: str
    row_count: int
    exported_by_name: str | None
    exported_at: str
    filters_json: str | None


def _format_date_str(iso_date: str, date_format: str) -> str:
    try:
        dt = date.fromisoformat(iso_date)
        py_fmt = date_format.replace("yyyy", "%Y").replace("MM", "%m").replace("dd", "%d")
        return dt.strftime(py_fmt)
    except ValueError:
        return iso_date


def _format_plain_amount(paise: int) -> str:
    return f"{(Decimal(int(paise)) / Decimal(100)).quantize(Decimal('0.01'))}"


class ExcelExportService:
    """Prepares and exports operational CSVs for the trust's Excel printing workbook."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    def list_profiles(
        self,
        actor: AuthenticatedUser,
        *,
        export_type: str | None = None,
    ) -> list[ExportProfile]:
        actor.require_permission(PERM_DATA_READ)
        db_type = _UI_TYPE_TO_DB_TYPE.get(export_type, export_type) if export_type else None
        where_sql = "WHERE is_active = 1 AND document_type = :dt" if db_type else "WHERE is_active = 1"
        params = {"dt": db_type} if db_type else {}
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT id, profile_name, document_type, column_mapping_json, "
                    "       date_format, amount_format, encoding "
                    f"FROM export_profiles {where_sql} ORDER BY id ASC;"
                ),
                params,
            ).fetchall()
        out: list[ExportProfile] = []
        for r in rows:
            raw_cols = json.loads(str(r[3]))
            cols = [
                ExportColumnMapping(source_field=str(c["source_field"]), target_heading=str(c["target_heading"]))
                for c in raw_cols
            ]
            out.append(
                ExportProfile(
                    id=int(r[0]),
                    profile_name=str(r[1]),
                    document_type=str(r[2]),
                    columns=cols,
                    date_format=str(r[4]),
                    amount_format=str(r[5]),
                    encoding=str(r[6]),
                )
            )
        return out

    def save_profile(
        self,
        actor: AuthenticatedUser,
        *,
        profile_name: str,
        export_type: str,
        columns: list[ExportColumnMapping],
        date_format: str = "dd-MM-yyyy",
    ) -> ExportProfile:
        actor.require_permission(PERM_DATA_WRITE)
        clean_name = (profile_name or "").strip()
        if not clean_name:
            raise ValueError("Profile name is required.")
        if not columns:
            raise ValueError("Select at least one column for the export profile.")
        db_type = _UI_TYPE_TO_DB_TYPE.get(export_type, "donation_receipt")
        payload = json.dumps(
            [{"source_field": c.source_field, "target_heading": c.target_heading} for c in columns],
            ensure_ascii=False,
        )
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO export_profiles "
                    "(profile_name, document_type, column_mapping_json, date_format, amount_format, encoding, is_active, created_at, updated_at) "
                    "VALUES (:name, :dtype, :mapping, :dfmt, 'plain_number', 'utf-8-sig', 1, :now, :now) "
                    "ON CONFLICT(profile_name) DO UPDATE SET "
                    "document_type = excluded.document_type, "
                    "column_mapping_json = excluded.column_mapping_json, "
                    "date_format = excluded.date_format, "
                    "updated_at = excluded.updated_at;"
                ),
                {"name": clean_name, "dtype": db_type, "mapping": payload, "dfmt": date_format, "now": now},
            )
        self.audit.log_event(
            action="export_profile_saved",
            user_id=actor.id,
            entity_type="export_profile",
            details={"profile_name": clean_name, "export_type": export_type, "columns": len(columns)},
        )
        return [p for p in self.list_profiles(actor) if p.profile_name == clean_name][0]

    def build_preview(
        self,
        actor: AuthenticatedUser,
        *,
        export_type: str,
        columns: list[ExportColumnMapping],
        date_from: str | None = None,
        date_to: str | None = None,
        status_filter: str | None = None,
        date_format: str = "dd-MM-yyyy",
    ) -> ExportPreviewResult:
        actor.require_permission(PERM_DATA_READ)
        if not columns:
            raise ValueError("Select at least one column to preview.")

        records = self._fetch_records(
            export_type=export_type,
            date_from=date_from,
            date_to=date_to,
            status_filter=status_filter,
            date_format=date_format,
        )
        headers = [c.target_heading for c in columns]
        rows: list[list[str]] = []
        warnings: list[str] = []

        for idx, rec in enumerate(records, start=1):
            row_vals: list[str] = []
            for col in columns:
                val = str(rec.get(col.source_field, ""))
                row_vals.append(val)
            if not rec.get("amount"):
                warnings.append(f"Row {idx} (ID {rec.get('id')}) has missing amount.")
            rows.append(row_vals)

        return ExportPreviewResult(
            export_type=export_type,
            headers=headers,
            rows=rows,
            warnings=warnings,
        )

    def export_csv(
        self,
        actor: AuthenticatedUser,
        preview: ExportPreviewResult,
        destination: Path,
        *,
        profile_id: int | None = None,
        filters: dict[str, Any] | None = None,
    ) -> Path:
        actor.require_permission(PERM_DATA_READ)
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(preview.headers)
            for row in preview.rows:
                writer.writerow(row)

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO export_history "
                    "(export_profile_id, document_type, file_name, filters_json, row_count, exported_by, exported_at) "
                    "VALUES (:pid, :dtype, :fname, :filters, :rcnt, :uid, :now);"
                ),
                {
                    "pid": profile_id,
                    "dtype": preview.export_type,
                    "fname": dest.name,
                    "filters": json.dumps(filters or {}, ensure_ascii=False),
                    "rcnt": len(preview.rows),
                    "uid": actor.id,
                    "now": now,
                },
            )

        self.audit.log_event(
            action="excel_csv_exported",
            user_id=actor.id,
            entity_type="export",
            details={"export_type": preview.export_type, "rows": len(preview.rows), "file": dest.name},
        )
        return dest

    def list_export_history(self, actor: AuthenticatedUser, *, limit: int = 100) -> list[ExportHistoryEntry]:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT e.id, e.document_type, e.file_name, e.row_count, u.username, e.exported_at, e.filters_json "
                    "FROM export_history e LEFT JOIN users u ON u.id = e.exported_by "
                    "ORDER BY e.id DESC LIMIT :limit;"
                ),
                {"limit": max(1, min(int(limit), 500))},
            ).fetchall()
        return [
            ExportHistoryEntry(
                id=int(r[0]),
                document_type=str(r[1]),
                file_name=str(r[2]),
                row_count=int(r[3]),
                exported_by_name=str(r[4]) if r[4] else None,
                exported_at=str(r[5]),
                filters_json=str(r[6]) if r[6] else None,
            )
            for r in rows
        ]

    def _fetch_records(
        self,
        *,
        export_type: str,
        date_from: str | None,
        date_to: str | None,
        status_filter: str | None,
        date_format: str,
    ) -> list[dict[str, str]]:
        params: dict[str, Any] = {}
        with self.db.session_scope() as session:
            if export_type == "donation_receipt":
                clauses = ["d.status = :st" if status_filter else "d.status = 'active'"]
                if status_filter:
                    params["st"] = status_filter
                if date_from:
                    clauses.append("d.donation_date >= :dfrom")
                    params["dfrom"] = date_from
                if date_to:
                    clauses.append("d.donation_date <= :dto")
                    params["dto"] = date_to
                rows = session.execute(
                    text(
                        "SELECT d.id, d.donation_date, dn.donor_name, d.amount_paise, "
                        "       COALESCE(d.payment_method, d.payment_mode), "
                        "       COALESCE(d.cheque_number, d.payment_reference, ''), "
                        "       COALESCE(d.bank_name, ''), d.purpose, d.status "
                        "FROM donations d JOIN donors dn ON dn.id = d.donor_id "
                        f"WHERE {' AND '.join(clauses)} ORDER BY d.donation_date ASC, d.id ASC;"
                    ),
                    params,
                ).fetchall()
                return [
                    {
                        "id": str(r[0]),
                        "donation_date": _format_date_str(str(r[1]), date_format),
                        "donor_name": str(r[2]),
                        "amount": _format_plain_amount(int(r[3])),
                        "amount_words": paise_to_words(int(r[3])),
                        "payment_method": str(r[4]).upper(),
                        "reference": str(r[5]),
                        "bank_name": str(r[6]),
                        "purpose": str(r[7]),
                        "status": str(r[8]),
                    }
                    for r in rows
                ]

            if export_type == "cheque":
                clauses = ["COALESCE(lifecycle_status,'draft') = :st" if status_filter else "COALESCE(lifecycle_status,'draft') != 'cancelled'"]
                if status_filter:
                    params["st"] = status_filter
                if date_from:
                    clauses.append("cheque_date >= :dfrom")
                    params["dfrom"] = date_from
                if date_to:
                    clauses.append("cheque_date <= :dto")
                    params["dto"] = date_to
                rows = session.execute(
                    text(
                        "SELECT id, cheque_number, cheque_date, payee_name, amount_paise, "
                        "       COALESCE(cheque_category, payment_type), crossing_enabled, "
                        "       COALESCE(bank_name,''), COALESCE(student_name,''), COALESCE(class_name,''), "
                        "       COALESCE(fee_term,''), COALESCE(remarks,''), COALESCE(lifecycle_status,'draft') "
                        f"FROM cheques WHERE {' AND '.join(clauses)} ORDER BY cheque_date ASC, id ASC;"
                    ),
                    params,
                ).fetchall()
                return [
                    {
                        "id": str(r[0]),
                        "cheque_number": str(r[1]),
                        "cheque_date": _format_date_str(str(r[2]), date_format),
                        "payee_name": str(r[3]),
                        "amount": _format_plain_amount(int(r[4])),
                        "amount_words": paise_to_words(int(r[4])),
                        "cheque_category": str(r[5]).title(),
                        "crossing": "A/C PAYEE ONLY" if bool(r[6]) else "",
                        "bank_name": str(r[7]),
                        "student_name": str(r[8]),
                        "class_name": str(r[9]),
                        "fee_term": str(r[10]),
                        "remarks": str(r[11]),
                        "lifecycle_status": str(r[12]),
                    }
                    for r in rows
                ]

            cat = "CP" if export_type == "payment_voucher_cp" else "BP"
            clauses = ["v.category = :cat", "v.status = :st" if status_filter else "v.status = 'active'"]
            params["cat"] = cat
            if status_filter:
                params["st"] = status_filter
            if date_from:
                clauses.append("v.voucher_date >= :dfrom")
                params["dfrom"] = date_from
            if date_to:
                clauses.append("v.voucher_date <= :dto")
                params["dto"] = date_to
            rows = session.execute(
                text(
                    "SELECT v.id, v.voucher_number, v.voucher_date, v.payee_or_source, v.amount_paise, "
                    "       v.payment_mode, COALESCE(c.cheque_number,''), COALESCE(v.payment_reference,''), "
                    "       COALESCE(v.purpose,''), v.status "
                    "FROM vouchers v LEFT JOIN cheques c ON c.id = v.cheque_id "
                    f"WHERE {' AND '.join(clauses)} ORDER BY v.voucher_date ASC, v.id ASC;"
                ),
                params,
            ).fetchall()
            return [
                {
                    "id": str(r[0]),
                    "voucher_number": str(r[1]),
                    "voucher_date": _format_date_str(str(r[2]), date_format),
                    "payee_or_source": str(r[3]),
                    "amount": _format_plain_amount(int(r[4])),
                    "amount_words": paise_to_words(int(r[4])),
                    "payment_mode": str(r[5]).title(),
                    "cheque_number": str(r[6]),
                    "payment_reference": str(r[7]),
                    "purpose": str(r[8]),
                    "status": str(r[9]),
                }
                for r in rows
            ]
