"""Offline Donations domain service: CRUD, dashboard, statements, CSV import & receipt mapping.

Enforces:
- Exact monetary storage in integer paise (Decimal parsing, never SQLite REAL).
- Default purpose: 'Donation towards Trust Activities'.
- Pre-printed receipt serial numbers: NEVER generates or prints a replacement serial number.
- Controlled void/cancel with reason & audit trail (no hard deletes of donations).
- RBAC enforcement inside the service layer (`data.read`, `data.write`, `print.execute`).
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

from sqlalchemy import text

from app.core.permissions import (
    PERM_DATA_READ,
    PERM_DATA_WRITE,
    PERM_DONATIONS_DELETE,
    AuthenticatedUser,
)
from app.domain.amount_words import format_paise_indian, paise_to_words, rupees_to_paise
from app.domain.text_wrap import DEFAULT_PAYEE_LINE1_MAX_CHARS, PayeeWrapResult, wrap_payee_name
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService

DEFAULT_DONATION_PURPOSE = "Donation towards Trust Activities"

PAYMENT_METHODS: tuple[tuple[str, str], ...] = (
    ("cash", "Cash"),
    ("upi", "UPI"),
    ("cheque", "Cheque"),
    ("neft", "NEFT"),
    ("imps", "IMPS"),
    ("bank_transfer", "Bank Transfer"),
    ("other", "Other"),
)
PAYMENT_METHOD_LABELS: dict[str, str] = dict(PAYMENT_METHODS)

# Maps detailed payment methods to baseline schema.sql CHECK-constrained payment_mode values.
_METHOD_TO_BASE_MODE: dict[str, str] = {
    "cash": "cash",
    "cheque": "cheque",
    "upi": "bank_transfer",
    "neft": "bank_transfer",
    "imps": "bank_transfer",
    "bank_transfer": "bank_transfer",
    "dd": "dd",
    "other": "other",
}

_SUPPORTED_ENCODINGS = ("utf-8-sig", "utf-8", "cp1252", "latin-1")

_SUPPORTED_DATE_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%Y/%m/%d",
    "%m/%d/%Y",
)

IMPORT_TARGET_FIELDS: tuple[tuple[str, str], ...] = (
    ("donor_name", "Donor Name *"),
    ("donation_date", "Donation Date *"),
    ("amount", "Amount (₹) *"),
    ("payment_method", "Payment Method"),
    ("cheque_number", "Cheque Number"),
    ("payment_reference", "Bank / UPI Ref Number"),
    ("bank_name", "Bank Name"),
    ("purpose", "Purpose"),
    ("description", "Description / Notes"),
    ("source_record_id", "Source Record ID"),
    ("phone", "Donor Phone"),
    ("email", "Donor Email"),
    ("address", "Donor Address"),
)


class DonationError(ValueError):
    """Raised on donation validation, voiding, or CSV import errors."""


@dataclass(frozen=True)
class DonationRecord:
    id: int
    donor_id: int
    donor_name: str
    donation_date: str
    amount_paise: int
    payment_mode: str
    payment_method: str
    payment_reference: str
    cheque_number: str
    bank_name: str
    purpose: str
    description: str
    source_record_id: str | None
    source_type: str
    import_batch_id: int | None
    status: str
    receipt_print_status: str
    last_printed_at: str | None
    print_count: int
    void_reason: str | None
    created_at: str
    updated_at: str | None

    @property
    def amount_display(self) -> str:
        return format_paise_indian(self.amount_paise)

    @property
    def amount_words(self) -> str:
        return paise_to_words(self.amount_paise)

    @property
    def payment_method_display(self) -> str:
        return PAYMENT_METHOD_LABELS.get(self.payment_method, self.payment_method.replace("_", " ").title())

    @property
    def reference_display(self) -> str:
        return self.cheque_number or self.payment_reference or ""


@dataclass(frozen=True)
class DonationDashboardStats:
    total_count: int
    total_amount_paise: int
    today_count: int
    today_amount_paise: int
    month_count: int
    month_amount_paise: int
    by_payment_method: dict[str, int]
    printed_count: int
    pending_print_count: int
    imported_count: int
    recent_donations: list[DonationRecord]


@dataclass(frozen=True)
class CsvPreview:
    file_path: Path
    file_name: str
    encoding: str
    sha256_hash: str
    headers: list[str]
    rows: list[dict[str, str]]
    total_rows: int


@dataclass
class StagedImportRow:
    row_number: int
    raw: dict[str, str]
    status: str  # 'valid' | 'invalid' | 'duplicate' | 'excluded'
    donor_name: str = ""
    donation_date: str = ""
    amount_paise: int = 0
    payment_method: str = "cash"
    cheque_number: str = ""
    payment_reference: str = ""
    bank_name: str = ""
    purpose: str = DEFAULT_DONATION_PURPOSE
    description: str = ""
    source_record_id: str | None = None
    phone: str = ""
    email: str = ""
    address: str = ""
    error_message: str = ""
    excluded: bool = False


@dataclass(frozen=True)
class ImportBatchSummary:
    id: int
    source_file_name: str
    imported_at: str
    total_rows: int
    accepted_rows: int
    rejected_rows: int
    duplicate_rows: int
    status: str
    imported_by_name: str | None


@dataclass(frozen=True)
class DonorStatement:
    donor_name: str
    date_from: str | None
    date_to: str | None
    donations: list[DonationRecord]
    total_amount_paise: int


def normalize_payment_method(raw: str | None) -> str:
    val = (raw or "").strip().lower().replace("-", "_").replace(" ", "_")
    if not val:
        return "cash"
    aliases = {
        "cash": "cash",
        "upi": "upi",
        "gpay": "upi",
        "phonepe": "upi",
        "paytm": "upi",
        "cheque": "cheque",
        "check": "cheque",
        "chq": "cheque",
        "neft": "neft",
        "imps": "imps",
        "rtgs": "bank_transfer",
        "bank": "bank_transfer",
        "bank_transfer": "bank_transfer",
        "online": "bank_transfer",
        "transfer": "bank_transfer",
        "other": "other",
    }
    if val in aliases:
        return aliases[val]
    raise DonationError(
        f"Unsupported payment method '{raw}'. "
        "Allowed: Cash, UPI, Cheque, NEFT, IMPS, Bank Transfer, Other."
    )


def parse_donation_date(raw: str) -> str:
    """Parse common date strings and return canonical ISO ``YYYY-MM-DD``."""
    s = (raw or "").strip()
    if not s:
        raise DonationError("Donation date is required.")
    for fmt in _SUPPORTED_DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    raise DonationError(f"Unrecognized date format '{raw}'. Use YYYY-MM-DD or DD-MM-YYYY.")


def build_receipt_field_data(
    donation: DonationRecord,
    *,
    date_format: str = "dd-MM-yyyy",
    max_payee_line1_chars: int = DEFAULT_PAYEE_LINE1_MAX_CHARS,
) -> dict[str, str]:
    """Centralized field-value mapping for Donation Receipt (DR) preview & printing.

    Both Payee Line 1 (`payee` / `payee_line_1`) and Payee Line 2 (`payee_copy` /
    `payee_line_2`) are derived from the SAME ``donation.donor_name`` using strict
    word-boundary wrapping (max 33 chars on line 1, never splitting words).

    IMPORTANT: ``receipt_number`` is intentionally omitted because the physical
    donation receipt booklet already has pre-printed serial numbers.
    """
    try:
        dt = date.fromisoformat(donation.donation_date)
        py_fmt = (
            date_format.replace("yyyy", "%Y").replace("MM", "%m").replace("dd", "%d")
        )
        formatted_date = dt.strftime(py_fmt)
    except ValueError:
        formatted_date = donation.donation_date

    wrapped: PayeeWrapResult = wrap_payee_name(
        donation.donor_name,
        max_line1_chars=max_payee_line1_chars,
    )
    ref = donation.cheque_number or donation.payment_reference or ""
    purpose_text = donation.purpose or DEFAULT_DONATION_PURPOSE

    return {
        "donor_name": donation.donor_name,
        "payee": wrapped.line1,
        "payee_line_1": wrapped.line1,
        "payee_copy": wrapped.line2,
        "payee_line_2": wrapped.line2,
        "date": formatted_date,
        "amount_digits": format_paise_indian(donation.amount_paise, include_symbol=False),
        "amount_words": donation.amount_words,
        "payment_mode": donation.payment_method_display,
        "cheque_number": ref,
        "bank_name": donation.bank_name,
        "purpose": purpose_text,
        "description": purpose_text,
        "remarks": donation.description or "",
    }


def load_csv_preview(file_path: Path, *, encoding: str | None = None) -> CsvPreview:
    """Read a CSV file safely offline, supporting UTF-8/BOM/Tamil text and quoting."""
    path = Path(file_path)
    if not path.is_file():
        raise DonationError(f"CSV file not found: {path}")

    raw_bytes = path.read_bytes()
    sha256_hash = hashlib.sha256(raw_bytes).hexdigest()

    encodings = (encoding,) if encoding else _SUPPORTED_ENCODINGS
    decoded: str | None = None
    used_encoding = "utf-8-sig"
    for enc in encodings:
        try:
            decoded = raw_bytes.decode(enc)
            used_encoding = enc
            break
        except UnicodeDecodeError:
            continue
    if decoded is None:
        raise DonationError("Could not decode CSV file. Save it as UTF-8 and try again.")

    reader = csv.DictReader(io.StringIO(decoded, newline=""))
    if not reader.fieldnames:
        raise DonationError("CSV file has no header row.")

    headers = [str(h).strip() for h in reader.fieldnames if h is not None]
    rows: list[dict[str, str]] = []
    for raw_row in reader:
        cleaned = {str(k).strip(): (str(v).strip() if v is not None else "") for k, v in raw_row.items() if k is not None}
        if any(cleaned.values()):
            rows.append(cleaned)

    return CsvPreview(
        file_path=path,
        file_name=path.name,
        encoding=used_encoding,
        sha256_hash=sha256_hash,
        headers=headers,
        rows=rows,
        total_rows=len(rows),
    )


def guess_column_mapping(headers: list[str]) -> dict[str, str]:
    """Best-effort initial header suggestion (always shown to user for confirmation)."""
    mapping: dict[str, str] = {}
    lowered = {h: h.lower().replace("_", " ").replace("-", " ").strip() for h in headers}

    rules: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("donor_name", ("donor name", "donor", "name", "payer", "received from")),
        ("donation_date", ("donation date", "date", "txn date", "receipt date")),
        ("amount", ("amount", "donation amount", "amt", "rupees", "value")),
        ("payment_method", ("payment mode", "payment method", "mode", "method", "type")),
        ("cheque_number", ("cheque no", "cheque number", "chq no", "check no")),
        ("payment_reference", ("reference", "ref no", "txn id", "transaction", "utr", "upi ref")),
        ("bank_name", ("bank name", "bank")),
        ("purpose", ("purpose", "cause", "towards")),
        ("description", ("description", "notes", "remarks", "narration")),
        ("source_record_id", ("source id", "record id", "sms id", "id", "entry id")),
        ("phone", ("phone", "mobile", "contact")),
        ("email", ("email", "e mail")),
        ("address", ("address",)),
    )
    used_headers: set[str] = set()
    for target, keywords in rules:
        for h in headers:
            if h in used_headers:
                continue
            hl = lowered[h]
            if any(kw == hl or kw in hl for kw in keywords):
                mapping[target] = h
                used_headers.add(h)
                break
    return mapping


class DonationService:
    """Service layer for Phase 5 Donations management."""

    def __init__(self, db: DatabaseManager, audit: AuditService, financial_integration=None) -> None:
        self.db = db
        self.audit = audit
        self.financial_integration = financial_integration

    # ------------------------------------------------------------------
    # Manual Create / Edit / Void
    # ------------------------------------------------------------------
    def create_donation(
        self,
        actor: AuthenticatedUser,
        *,
        donor_name: str,
        donation_date: str,
        amount_paise: int,
        payment_method: str,
        cheque_number: str = "",
        payment_reference: str = "",
        bank_name: str = "",
        purpose: str = DEFAULT_DONATION_PURPOSE,
        description: str = "",
        source_record_id: str | None = None,
        source_type: str = "manual",
        import_batch_id: int | None = None,
        phone: str = "",
        email: str = "",
        address: str = "",
    ) -> DonationRecord:
        actor.require_permission(PERM_DATA_WRITE)
        clean_donor = (donor_name or "").strip()
        if not clean_donor:
            raise DonationError("Donor name is required.")
        iso_date = parse_donation_date(donation_date)
        if not isinstance(amount_paise, int) or amount_paise <= 0:
            raise DonationError("Donation amount must be greater than zero.")

        method = normalize_payment_method(payment_method)
        base_mode = _METHOD_TO_BASE_MODE[method]
        clean_purpose = (purpose or "").strip() or DEFAULT_DONATION_PURPOSE
        clean_source_id = (source_record_id or "").strip() or None
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        try:
            with self.db.session_scope() as session:
                donor_id = self._get_or_create_donor(
                    session,
                    donor_name=clean_donor,
                    phone=phone,
                    email=email,
                    address=address,
                    now=now,
                )
                res = session.execute(
                    text(
                        "INSERT INTO donations "
                        "(donor_id, source_record_id, donation_date, amount_paise, payment_mode, "
                        " payment_method, payment_reference, cheque_number, bank_name, purpose, "
                        " description, import_batch_id, source_type, status, receipt_print_status, "
                        " created_by, created_at, updated_at) "
                        "VALUES (:donor_id, :source_id, :ddate, :paise, :base_mode, :method, "
                        "        :ref, :chq, :bank, :purpose, :desc, :batch_id, :stype, 'active', "
                        "        'pending', :uid, :now, :now);"
                    ),
                    {
                        "donor_id": donor_id,
                        "source_id": clean_source_id,
                        "ddate": iso_date,
                        "paise": amount_paise,
                        "base_mode": base_mode,
                        "method": method,
                        "ref": (payment_reference or "").strip() or None,
                        "chq": (cheque_number or "").strip() or None,
                        "bank": (bank_name or "").strip() or None,
                        "purpose": clean_purpose,
                        "desc": (description or "").strip() or None,
                        "batch_id": import_batch_id,
                        "stype": source_type if source_type in ("manual", "csv_import") else "manual",
                        "uid": actor.id,
                        "now": now,
                    },
                )
                donation_id = int(res.lastrowid)  # type: ignore[arg-type]
                if self.financial_integration is not None:
                    self.financial_integration.post_donation(
                        actor,
                        donation_id=donation_id,
                        tx_date=iso_date,
                        amount_paise=amount_paise,
                        payment_mode=base_mode,
                        description=(description or "").strip() or f"Donation from {clean_donor}",
                        session=session,
                    )
        except Exception as exc:
            if "UNIQUE constraint failed" in str(exc):
                raise DonationError(f"Duplicate source record ID: '{clean_source_id}'.") from exc
            raise

        self.audit.log_event(
            action="donation_created",
            user_id=actor.id,
            entity_type="donation",
            entity_id=donation_id,
            details={
                "donor_name": clean_donor,
                "amount_paise": amount_paise,
                "payment_method": method,
                "source_type": source_type,
            },
        )
        return self.get_donation(actor, donation_id)

    def update_donation(
        self,
        actor: AuthenticatedUser,
        donation_id: int,
        *,
        donor_name: str,
        donation_date: str,
        amount_paise: int,
        payment_method: str,
        cheque_number: str = "",
        payment_reference: str = "",
        bank_name: str = "",
        purpose: str = DEFAULT_DONATION_PURPOSE,
        description: str = "",
    ) -> DonationRecord:
        actor.require_permission(PERM_DATA_WRITE)
        clean_donor = (donor_name or "").strip()
        if not clean_donor:
            raise DonationError("Donor name is required.")
        iso_date = parse_donation_date(donation_date)
        if not isinstance(amount_paise, int) or amount_paise <= 0:
            raise DonationError("Donation amount must be greater than zero.")
        method = normalize_payment_method(payment_method)
        base_mode = _METHOD_TO_BASE_MODE[method]
        clean_purpose = (purpose or "").strip() or DEFAULT_DONATION_PURPOSE
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            existing = session.execute(
                text("SELECT status, amount_paise FROM donations WHERE id = :id;"),
                {"id": donation_id},
            ).fetchone()
            if existing is None:
                raise DonationError(f"Donation #{donation_id} not found.")
            if str(existing[0]) == "voided":
                raise DonationError("Voided donations cannot be edited.")

            donor_id = self._get_or_create_donor(session, donor_name=clean_donor, now=now)
            session.execute(
                text(
                    "UPDATE donations SET donor_id = :donor_id, donation_date = :ddate, "
                    "amount_paise = :paise, payment_mode = :base_mode, payment_method = :method, "
                    "payment_reference = :ref, cheque_number = :chq, bank_name = :bank, "
                    "purpose = :purpose, description = :desc, updated_at = :now "
                    "WHERE id = :id;"
                ),
                {
                    "id": donation_id,
                    "donor_id": donor_id,
                    "ddate": iso_date,
                    "paise": amount_paise,
                    "base_mode": base_mode,
                    "method": method,
                    "ref": (payment_reference or "").strip() or None,
                    "chq": (cheque_number or "").strip() or None,
                    "bank": (bank_name or "").strip() or None,
                    "purpose": clean_purpose,
                    "desc": (description or "").strip() or None,
                    "now": now,
                },
            )
            if self.financial_integration is not None:
                self.financial_integration.repost_donation_on_edit(
                    actor,
                    donation_id=donation_id,
                    tx_date=iso_date,
                    amount_paise=amount_paise,
                    payment_mode=base_mode,
                    description=(description or "").strip() or f"Donation from {clean_donor}",
                    session=session,
                )

        self.audit.log_event(
            action="donation_updated",
            user_id=actor.id,
            entity_type="donation",
            entity_id=donation_id,
            details={"donor_name": clean_donor, "amount_paise": amount_paise, "payment_method": method},
        )
        return self.get_donation(actor, donation_id)

    def void_donation(
        self,
        actor: AuthenticatedUser,
        donation_id: int,
        *,
        reason: str,
    ) -> DonationRecord:
        """Controlled void/cancel preserving full financial & audit history (never hard-deletes)."""
        actor.require_permission(PERM_DATA_WRITE)
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise DonationError("A reason is required to void a donation.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            existing = session.execute(
                text("SELECT status FROM donations WHERE id = :id;"),
                {"id": donation_id},
            ).fetchone()
            if existing is None:
                raise DonationError(f"Donation #{donation_id} not found.")
            if str(existing[0]) == "voided":
                raise DonationError("This donation is already voided.")

            session.execute(
                text(
                    "UPDATE donations SET status = 'voided', void_reason = :reason, "
                    "voided_at = :now, voided_by = :uid, updated_at = :now WHERE id = :id;"
                ),
                {"id": donation_id, "reason": clean_reason, "now": now, "uid": actor.id},
            )
            if self.financial_integration is not None:
                self.financial_integration.reverse_donation(
                    actor,
                    donation_id=donation_id,
                    reason=clean_reason,
                    session=session,
                )

        self.audit.log_event(
            action="donation_voided",
            user_id=actor.id,
            entity_type="donation",
            entity_id=donation_id,
            details={"reason": clean_reason},
        )
        return self.get_donation(actor, donation_id)

    def mark_receipt_printed(
        self,
        actor: AuthenticatedUser,
        donation_id: int,
        *,
        outcome: str = "submitted",
    ) -> None:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        status_val = "confirmed" if outcome == "operator_confirmed" else "submitted"
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "UPDATE donations SET receipt_print_status = :status, "
                    "last_printed_at = :now, print_count = COALESCE(print_count, 0) + 1, "
                    "updated_at = :now WHERE id = :id;"
                ),
                {"id": donation_id, "status": status_val, "now": now},
            )

    def delete_donation(
        self,
        actor: AuthenticatedUser,
        donation_id: int,
        *,
        reason: str,
    ) -> dict[str, Any]:
        """Permanently delete an eligible unprinted, unlinked donation (Administrator only).

        Blocks deletion and directs the user to Void instead if the donation has:
        - receipt print history (`print_jobs` or `print_count > 0` / non-pending status), or
        - linked import/financial history (`donation_import_rows`).

        Preserves full audit metadata in `audit_logs` after the row is removed.
        """
        actor.require_permission(PERM_DONATIONS_DELETE)
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise DonationError("A deletion reason is required.")

        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT d.id, dn.donor_name, d.donation_date, d.amount_paise, "
                    "       COALESCE(d.payment_method, d.payment_mode), d.status, "
                    "       COALESCE(d.receipt_print_status, 'pending'), COALESCE(d.print_count, 0) "
                    "FROM donations d JOIN donors dn ON dn.id = d.donor_id "
                    "WHERE d.id = :id;"
                ),
                {"id": donation_id},
            ).fetchone()
            if row is None:
                raise DonationError(f"Donation #{donation_id} not found.")

            donor_name = str(row[1])
            donation_date = str(row[2])
            amount_paise = int(row[3])
            payment_method = str(row[4])
            status = str(row[5])
            print_status = str(row[6])
            print_count = int(row[7])

            print_jobs_count = int(
                session.execute(
                    text(
                        "SELECT COUNT(*) FROM print_jobs "
                        "WHERE document_type = 'donation_receipt' AND document_id = :id;"
                    ),
                    {"id": donation_id},
                ).scalar_one()
            )
            if print_count > 0 or print_status != "pending" or print_jobs_count > 0:
                raise DonationError(
                    f"Cannot permanently delete donation #{donation_id} because it has receipt "
                    "print history. Use 'Void' instead to preserve financial and print records."
                )

            import_links = int(
                session.execute(
                    text("SELECT COUNT(*) FROM donation_import_rows WHERE donation_id = :id;"),
                    {"id": donation_id},
                ).scalar_one()
            )
            if import_links > 0:
                raise DonationError(
                    f"Cannot permanently delete donation #{donation_id} because it is linked to "
                    "CSV import history. Use 'Void' instead to preserve historical traceability."
                )

            session.execute(text("DELETE FROM donations WHERE id = :id;"), {"id": donation_id})

        details = {
            "donation_id": donation_id,
            "donor_name": donor_name,
            "donation_date": donation_date,
            "amount_paise": amount_paise,
            "payment_method": payment_method,
            "previous_status": status,
            "reason": clean_reason,
            "deleted_by": actor.username,
        }
        self.audit.log_event(
            action="donation_deleted",
            user_id=actor.id,
            entity_type="donation",
            entity_id=donation_id,
            details=details,
        )
        return details

    # ------------------------------------------------------------------
    # Queries, Search, Dashboard & Donor Statements
    # ------------------------------------------------------------------
    def get_donation(self, actor: AuthenticatedUser, donation_id: int) -> DonationRecord:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT d.id, d.donor_id, dn.donor_name, d.donation_date, d.amount_paise, "
                    "       d.payment_mode, COALESCE(d.payment_method, d.payment_mode), "
                    "       COALESCE(d.payment_reference, ''), COALESCE(d.cheque_number, ''), "
                    "       COALESCE(d.bank_name, ''), d.purpose, COALESCE(d.description, ''), "
                    "       d.source_record_id, COALESCE(d.source_type, 'manual'), d.import_batch_id, "
                    "       d.status, COALESCE(d.receipt_print_status, 'pending'), d.last_printed_at, "
                    "       COALESCE(d.print_count, 0), d.void_reason, d.created_at, d.updated_at "
                    "FROM donations d JOIN donors dn ON dn.id = d.donor_id "
                    "WHERE d.id = :id;"
                ),
                {"id": donation_id},
            ).fetchone()
        if row is None:
            raise DonationError(f"Donation #{donation_id} not found.")
        return self._row_to_record(row)

    def search_donations(
        self,
        actor: AuthenticatedUser,
        *,
        query: str = "",
        date_from: str | None = None,
        date_to: str | None = None,
        payment_method: str | None = None,
        min_amount_paise: int | None = None,
        max_amount_paise: int | None = None,
        source_type: str | None = None,
        print_status: str | None = None,
        include_voided: bool = True,
        limit: int = 500,
        offset: int = 0,
    ) -> list[DonationRecord]:
        actor.require_permission(PERM_DATA_READ)
        clauses: list[str] = []
        params: dict[str, Any] = {"limit": max(1, min(int(limit), 2000)), "offset": max(0, int(offset))}

        if not include_voided:
            clauses.append("d.status = 'active'")
        if query.strip():
            clauses.append(
                "(LOWER(dn.donor_name) LIKE :q OR LOWER(COALESCE(d.payment_reference,'')) LIKE :q "
                "OR LOWER(COALESCE(d.cheque_number,'')) LIKE :q OR LOWER(d.purpose) LIKE :q)"
            )
            params["q"] = f"%{query.strip().lower()}%"
        if date_from:
            clauses.append("d.donation_date >= :dfrom")
            params["dfrom"] = date_from
        if date_to:
            clauses.append("d.donation_date <= :dto")
            params["dto"] = date_to
        if payment_method:
            clauses.append("COALESCE(d.payment_method, d.payment_mode) = :pm")
            params["pm"] = payment_method
        if min_amount_paise is not None:
            clauses.append("d.amount_paise >= :min_amt")
            params["min_amt"] = int(min_amount_paise)
        if max_amount_paise is not None:
            clauses.append("d.amount_paise <= :max_amt")
            params["max_amt"] = int(max_amount_paise)
        if source_type in ("manual", "csv_import"):
            clauses.append("COALESCE(d.source_type, 'manual') = :stype")
            params["stype"] = source_type
        if print_status == "printed":
            clauses.append("COALESCE(d.receipt_print_status, 'pending') IN ('submitted','confirmed')")
        elif print_status == "pending":
            clauses.append("COALESCE(d.receipt_print_status, 'pending') = 'pending'")

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT d.id, d.donor_id, dn.donor_name, d.donation_date, d.amount_paise, "
                    "       d.payment_mode, COALESCE(d.payment_method, d.payment_mode), "
                    "       COALESCE(d.payment_reference, ''), COALESCE(d.cheque_number, ''), "
                    "       COALESCE(d.bank_name, ''), d.purpose, COALESCE(d.description, ''), "
                    "       d.source_record_id, COALESCE(d.source_type, 'manual'), d.import_batch_id, "
                    "       d.status, COALESCE(d.receipt_print_status, 'pending'), d.last_printed_at, "
                    "       COALESCE(d.print_count, 0), d.void_reason, d.created_at, d.updated_at "
                    "FROM donations d JOIN donors dn ON dn.id = d.donor_id "
                    f"{where_sql} "
                    "ORDER BY d.donation_date DESC, d.id DESC "
                    "LIMIT :limit OFFSET :offset;"
                ),
                params,
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def get_dashboard_stats(self, actor: AuthenticatedUser) -> DonationDashboardStats:
        actor.require_permission(PERM_DATA_READ)
        today_iso = date.today().isoformat()
        month_prefix = today_iso[:7]

        with self.db.session_scope() as session:
            totals = session.execute(
                text(
                    "SELECT COUNT(*), COALESCE(SUM(amount_paise), 0) "
                    "FROM donations WHERE status = 'active';"
                )
            ).fetchone()
            today_row = session.execute(
                text(
                    "SELECT COUNT(*), COALESCE(SUM(amount_paise), 0) "
                    "FROM donations WHERE status = 'active' AND donation_date = :today;"
                ),
                {"today": today_iso},
            ).fetchone()
            month_row = session.execute(
                text(
                    "SELECT COUNT(*), COALESCE(SUM(amount_paise), 0) "
                    "FROM donations WHERE status = 'active' AND donation_date LIKE :mp;"
                ),
                {"mp": f"{month_prefix}%"},
            ).fetchone()
            by_method_rows = session.execute(
                text(
                    "SELECT COALESCE(payment_method, payment_mode), COALESCE(SUM(amount_paise), 0) "
                    "FROM donations WHERE status = 'active' "
                    "GROUP BY COALESCE(payment_method, payment_mode);"
                )
            ).fetchall()
            printed = session.execute(
                text(
                    "SELECT COUNT(*) FROM donations "
                    "WHERE status = 'active' AND COALESCE(receipt_print_status,'pending') IN ('submitted','confirmed');"
                )
            ).scalar_one()
            pending = session.execute(
                text(
                    "SELECT COUNT(*) FROM donations "
                    "WHERE status = 'active' AND COALESCE(receipt_print_status,'pending') = 'pending';"
                )
            ).scalar_one()
            imported = session.execute(
                text(
                    "SELECT COUNT(*) FROM donations "
                    "WHERE status = 'active' AND COALESCE(source_type,'manual') = 'csv_import';"
                )
            ).scalar_one()

        recent = self.search_donations(actor, limit=10)
        return DonationDashboardStats(
            total_count=int(totals[0]) if totals else 0,
            total_amount_paise=int(totals[1]) if totals else 0,
            today_count=int(today_row[0]) if today_row else 0,
            today_amount_paise=int(today_row[1]) if today_row else 0,
            month_count=int(month_row[0]) if month_row else 0,
            month_amount_paise=int(month_row[1]) if month_row else 0,
            by_payment_method={str(r[0]): int(r[1]) for r in by_method_rows},
            printed_count=int(printed),
            pending_print_count=int(pending),
            imported_count=int(imported),
            recent_donations=recent,
        )

    def get_donor_statement(
        self,
        actor: AuthenticatedUser,
        *,
        donor_name: str,
        date_from: str | None = None,
        date_to: str | None = None,
    ) -> DonorStatement:
        """Build a donor-wise statement from original donation records (no duplicate records)."""
        actor.require_permission(PERM_DATA_READ)
        records = self.search_donations(
            actor,
            query=donor_name,
            date_from=date_from,
            date_to=date_to,
            include_voided=False,
            limit=1000,
        )
        total_paise = sum(r.amount_paise for r in records)
        return DonorStatement(
            donor_name=donor_name.strip(),
            date_from=date_from,
            date_to=date_to,
            donations=records,
            total_amount_paise=total_paise,
        )

    # ------------------------------------------------------------------
    # Staged Offline CSV Import
    # ------------------------------------------------------------------
    def stage_csv_rows(
        self,
        actor: AuthenticatedUser,
        preview: CsvPreview,
        column_mapping: dict[str, str],
    ) -> list[StagedImportRow]:
        """Validate mapped CSV rows and flag duplicates BEFORE committing."""
        actor.require_permission(PERM_DATA_WRITE)
        if not column_mapping.get("donor_name") or not column_mapping.get("donation_date") or not column_mapping.get("amount"):
            raise DonationError("Map Donor Name, Donation Date, and Amount before validating.")

        existing_source_ids, existing_fingerprints = self._load_existing_dedup_sets()
        seen_batch_source_ids: set[str] = set()
        seen_batch_fps: set[tuple[str, str, int, str]] = set()

        staged: list[StagedImportRow] = []
        for idx, raw in enumerate(preview.rows, start=1):
            def _val(target: str) -> str:
                col = column_mapping.get(target, "")
                return raw.get(col, "").strip() if col else ""

            row = StagedImportRow(
                row_number=idx,
                raw=raw,
                status="valid",
                donor_name=_val("donor_name"),
                cheque_number=_val("cheque_number"),
                payment_reference=_val("payment_reference"),
                bank_name=_val("bank_name"),
                purpose=_val("purpose") or DEFAULT_DONATION_PURPOSE,
                description=_val("description"),
                source_record_id=_val("source_record_id") or None,
                phone=_val("phone"),
                email=_val("email"),
                address=_val("address"),
            )
            errors: list[str] = []
            if not row.donor_name:
                errors.append("Missing donor name")
            try:
                row.donation_date = parse_donation_date(_val("donation_date"))
            except DonationError as exc:
                errors.append(str(exc))
            try:
                paise = rupees_to_paise(_val("amount"))
                if paise <= 0:
                    errors.append("Amount must be greater than zero")
                row.amount_paise = paise
            except ValueError as exc:
                errors.append(str(exc))
            try:
                row.payment_method = normalize_payment_method(_val("payment_method"))
            except DonationError as exc:
                errors.append(str(exc))

            if errors:
                row.status = "invalid"
                row.error_message = "; ".join(errors)
                staged.append(row)
                continue

            ref_key = (row.cheque_number or row.payment_reference).lower()
            fp = (row.donor_name.lower(), row.donation_date, row.amount_paise, ref_key)
            if (
                (row.source_record_id and (row.source_record_id in existing_source_ids or row.source_record_id in seen_batch_source_ids))
                or fp in existing_fingerprints
                or fp in seen_batch_fps
            ):
                row.status = "duplicate"
                row.error_message = "Possible duplicate record (already imported or repeated in file)"
            else:
                if row.source_record_id:
                    seen_batch_source_ids.add(row.source_record_id)
                seen_batch_fps.add(fp)
            staged.append(row)

        return staged

    def commit_csv_import(
        self,
        actor: AuthenticatedUser,
        preview: CsvPreview,
        column_mapping: dict[str, str],
        staged_rows: list[StagedImportRow],
        *,
        include_duplicates: bool = False,
    ) -> ImportBatchSummary:
        """Commit validated staged rows inside SQLite transactions and record import history."""
        actor.require_permission(PERM_DATA_WRITE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        accepted = 0
        rejected = 0
        duplicates = 0

        with self.db.session_scope() as session:
            res = session.execute(
                text(
                    "INSERT INTO import_batches "
                    "(source_file_name, source_module, imported_at, total_rows, accepted_rows, "
                    " rejected_rows, duplicate_rows, status, imported_by, file_sha256, column_mapping_json) "
                    "VALUES (:fname, 'donations', :now, :total, 0, 0, 0, 'completed', :uid, :sha, :mapping);"
                ),
                {
                    "fname": preview.file_name,
                    "now": now,
                    "total": len(staged_rows),
                    "uid": actor.id,
                    "sha": preview.sha256_hash,
                    "mapping": json.dumps(column_mapping, ensure_ascii=False),
                },
            )
            batch_id = int(res.lastrowid)  # type: ignore[arg-type]

            for srow in staged_rows:
                donation_id: int | None = None
                row_status: str
                err_msg = srow.error_message or None

                if srow.excluded:
                    row_status = "excluded"
                    rejected += 1
                elif srow.status == "invalid":
                    row_status = "rejected"
                    rejected += 1
                elif srow.status == "duplicate" and not include_duplicates:
                    row_status = "duplicate"
                    duplicates += 1
                else:
                    donor_id = self._get_or_create_donor(
                        session,
                        donor_name=srow.donor_name,
                        phone=srow.phone,
                        email=srow.email,
                        address=srow.address,
                        now=now,
                    )
                    base_mode = _METHOD_TO_BASE_MODE[srow.payment_method]
                    d_res = session.execute(
                        text(
                            "INSERT INTO donations "
                            "(donor_id, source_record_id, donation_date, amount_paise, payment_mode, "
                            " payment_method, payment_reference, cheque_number, bank_name, purpose, "
                            " description, import_batch_id, source_type, status, receipt_print_status, "
                            " created_by, created_at, updated_at) "
                            "VALUES (:donor_id, :source_id, :ddate, :paise, :base_mode, :method, "
                            "        :ref, :chq, :bank, :purpose, :desc, :batch_id, 'csv_import', 'active', "
                            "        'pending', :uid, :now, :now);"
                        ),
                        {
                            "donor_id": donor_id,
                            "source_id": srow.source_record_id,
                            "ddate": srow.donation_date,
                            "paise": srow.amount_paise,
                            "base_mode": base_mode,
                            "method": srow.payment_method,
                            "ref": srow.payment_reference or None,
                            "chq": srow.cheque_number or None,
                            "bank": srow.bank_name or None,
                            "purpose": srow.purpose or DEFAULT_DONATION_PURPOSE,
                            "desc": srow.description or None,
                            "batch_id": batch_id,
                            "uid": actor.id,
                            "now": now,
                        },
                    )
                    donation_id = int(d_res.lastrowid)  # type: ignore[arg-type]
                    if self.financial_integration is not None:
                        self.financial_integration.post_donation(
                            actor,
                            donation_id=donation_id,
                            tx_date=srow.donation_date,
                            amount_paise=srow.amount_paise,
                            payment_mode=base_mode,
                            description=srow.description or f"Donation from {srow.donor_name}",
                            session=session,
                        )
                    row_status = "accepted"
                    accepted += 1

                session.execute(
                    text(
                        "INSERT INTO donation_import_rows "
                        "(batch_id, row_number, raw_json, status, error_message, donation_id, created_at) "
                        "VALUES (:batch_id, :rnum, :raw, :status, :err, :did, :now);"
                    ),
                    {
                        "batch_id": batch_id,
                        "rnum": srow.row_number,
                        "raw": json.dumps(srow.raw, ensure_ascii=False),
                        "status": row_status,
                        "err": err_msg,
                        "did": donation_id,
                        "now": now,
                    },
                )

            session.execute(
                text(
                    "UPDATE import_batches SET accepted_rows = :acc, rejected_rows = :rej, "
                    "duplicate_rows = :dup WHERE id = :id;"
                ),
                {"acc": accepted, "rej": rejected, "dup": duplicates, "id": batch_id},
            )

        self.audit.log_event(
            action="donations_csv_imported",
            user_id=actor.id,
            entity_type="import_batch",
            entity_id=batch_id,
            details={
                "file_name": preview.file_name,
                "total": len(staged_rows),
                "accepted": accepted,
                "rejected": rejected,
                "duplicates": duplicates,
            },
        )
        return self.list_import_history(actor, limit=1)[0]

    def list_import_history(self, actor: AuthenticatedUser, *, limit: int = 100) -> list[ImportBatchSummary]:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT b.id, b.source_file_name, b.imported_at, b.total_rows, "
                    "       b.accepted_rows, b.rejected_rows, b.duplicate_rows, b.status, u.username "
                    "FROM import_batches b "
                    "LEFT JOIN users u ON u.id = b.imported_by "
                    "WHERE b.source_module = 'donations' "
                    "ORDER BY b.id DESC LIMIT :limit;"
                ),
                {"limit": max(1, min(int(limit), 500))},
            ).fetchall()
        return [
            ImportBatchSummary(
                id=int(r[0]),
                source_file_name=str(r[1]),
                imported_at=str(r[2]),
                total_rows=int(r[3]),
                accepted_rows=int(r[4]),
                rejected_rows=int(r[5]),
                duplicate_rows=int(r[6]),
                status=str(r[7]),
                imported_by_name=str(r[8]) if r[8] else None,
            )
            for r in rows
        ]

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------
    def _load_existing_dedup_sets(self) -> tuple[set[str], set[tuple[str, str, int, str]]]:
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT d.source_record_id, dn.donor_name, d.donation_date, d.amount_paise, "
                    "       COALESCE(d.cheque_number, d.payment_reference, '') "
                    "FROM donations d JOIN donors dn ON dn.id = d.donor_id "
                    "WHERE d.status = 'active';"
                )
            ).fetchall()
        source_ids = {str(r[0]) for r in rows if r[0]}
        fps = {(str(r[1]).lower(), str(r[2]), int(r[3]), str(r[4]).lower()) for r in rows}
        return source_ids, fps

    @staticmethod
    def _get_or_create_donor(
        session,
        *,
        donor_name: str,
        phone: str = "",
        email: str = "",
        address: str = "",
        now: str,
    ) -> int:
        existing = session.execute(
            text("SELECT id FROM donors WHERE LOWER(donor_name) = LOWER(:name) LIMIT 1;"),
            {"name": donor_name},
        ).fetchone()
        if existing is not None:
            return int(existing[0])
        res = session.execute(
            text(
                "INSERT INTO donors (donor_name, phone, email, address, created_at, updated_at) "
                "VALUES (:name, :phone, :email, :address, :now, :now);"
            ),
            {
                "name": donor_name,
                "phone": (phone or "").strip() or None,
                "email": (email or "").strip() or None,
                "address": (address or "").strip() or None,
                "now": now,
            },
        )
        return int(res.lastrowid)  # type: ignore[arg-type]

    @staticmethod
    def _row_to_record(r) -> DonationRecord:
        return DonationRecord(
            id=int(r[0]),
            donor_id=int(r[1]),
            donor_name=str(r[2]),
            donation_date=str(r[3]),
            amount_paise=int(r[4]),
            payment_mode=str(r[5]),
            payment_method=str(r[6]),
            payment_reference=str(r[7]),
            cheque_number=str(r[8]),
            bank_name=str(r[9]),
            purpose=str(r[10]),
            description=str(r[11]),
            source_record_id=str(r[12]) if r[12] else None,
            source_type=str(r[13]),
            import_batch_id=int(r[14]) if r[14] is not None else None,
            status=str(r[15]),
            receipt_print_status=str(r[16]),
            last_printed_at=str(r[17]) if r[17] else None,
            print_count=int(r[18]),
            void_reason=str(r[19]) if r[19] else None,
            created_at=str(r[20]),
            updated_at=str(r[21]) if r[21] else None,
        )
