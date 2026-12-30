"""Phase 6 Cheque Management service: entry, cheque books, CSV import, lifecycle & print mapping.

Physical cheque size: 213.5 × 94 mm (two separate layouts: Front and Reverse).
Reuses `amount_words`, `text_wrap`, and `donation_service.load_csv_preview`.
No voucher records or numbers are created here (reserved for Phase 7).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import text

from app.core.permissions import (
    PERM_DATA_READ,
    PERM_DATA_WRITE,
    PERM_CHEQUES_DELETE,
    AuthenticatedUser,
)
from app.domain.amount_words import format_paise_indian, paise_to_words, rupees_to_paise
from app.domain.text_wrap import wrap_payee_name
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService
from app.services.donation_service import (
    CsvPreview,
    ImportBatchSummary,
    parse_donation_date,
)

CHEQUE_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("scholarship", "Scholarship"),
    ("institution", "Institution / College Fee"),
    ("book_stationery", "Book & Stationery"),
    ("self", "Self"),
    ("member", "Member"),
    ("salary", "Salary"),
    ("rent", "Rent"),
    ("fd", "Fixed Deposit"),
    ("other", "Other"),
)
CHEQUE_CATEGORY_LABELS: dict[str, str] = dict(CHEQUE_CATEGORIES)

# Maps Phase 6 categories to baseline schema.sql `cheques.payment_type` CHECK constraint.
_CATEGORY_TO_PAYMENT_TYPE: dict[str, str] = {
    "scholarship": "scholarship",
    "institution": "scholarship",
    "book_stationery": "scholarship",
    "self": "self",
    "member": "member",
    "salary": "salary",
    "rent": "rent",
    "fd": "fd",
    "other": "other",
}

CHEQUE_LIFECYCLE_STATUSES: tuple[str, ...] = (
    "draft",
    "ready",
    "issued",
    "printed",
    "reprinted",
    "cancelled",
)

CHEQUE_IMPORT_TARGET_FIELDS: tuple[tuple[str, str], ...] = (
    ("cheque_number", "Cheque Number *"),
    ("cheque_date", "Cheque Date *"),
    ("payee_name", "Payee Name *"),
    ("amount", "Amount (₹) *"),
    ("cheque_category", "Category"),
    ("bank_name", "Bank Name"),
    ("student_name", "Student Name"),
    ("class_name", "Class"),
    ("fee_term", "Fee Term"),
    ("remarks", "Remarks"),
    ("source_record_id", "Source Record ID"),
)

# Categories where crossing is NOT forced by default.
NON_FORCED_CROSSING_CATEGORIES: frozenset[str] = frozenset({"self", "member"})
# Categories where scholarship/student reverse details apply.
SCHOLARSHIP_CATEGORIES: frozenset[str] = frozenset({"scholarship", "institution"})


class ChequeError(ValueError):
    """Raised on cheque validation, duplicate cheque number, book, or import errors."""


@dataclass(frozen=True)
class ChequeBookRecord:
    id: int
    bank_name: str
    account_label: str
    starting_number: str
    ending_number: str
    next_number: str
    low_leaf_threshold: int
    status: str
    notes: str
    is_active: bool
    total_leaves: int
    used_leaves: int
    cancelled_leaves: int
    remaining_leaves: int
    is_low_leaves: bool


@dataclass(frozen=True)
class ChequeRecord:
    id: int
    cheque_book_id: int | None
    cheque_number: str
    cheque_date: str
    payee_name: str
    amount_paise: int
    payment_type: str
    cheque_category: str
    crossing_enabled: bool
    bank_name: str
    account_label: str
    student_name: str
    class_name: str
    fee_term: str
    remarks: str
    voucher_ref: str
    source_record_id: str | None
    source_type: str
    import_batch_id: int | None
    status: str
    lifecycle_status: str
    print_count_front: int
    print_count_back: int
    last_printed_front_at: str | None
    last_printed_back_at: str | None
    cancel_reason: str | None
    created_at: str

    @property
    def amount_display(self) -> str:
        return format_paise_indian(self.amount_paise)

    @property
    def amount_words(self) -> str:
        return paise_to_words(self.amount_paise)

    @property
    def category_display(self) -> str:
        return CHEQUE_CATEGORY_LABELS.get(self.cheque_category, self.cheque_category.title())

    @property
    def is_scholarship_related(self) -> bool:
        return self.cheque_category in SCHOLARSHIP_CATEGORIES


@dataclass(frozen=True)
class ChequeDashboardStats:
    total_count: int
    draft_count: int
    ready_count: int
    printed_count: int
    cancelled_count: int
    total_amount_paise: int
    low_leaf_books: list[ChequeBookRecord]
    issued_count: int = 0
    cleared_count: int = 0


@dataclass
class StagedChequeRow:
    row_number: int
    raw: dict[str, str]
    status: str  # 'valid' | 'invalid' | 'duplicate' | 'excluded'
    cheque_number: str = ""
    cheque_date: str = ""
    payee_name: str = ""
    amount_paise: int = 0
    cheque_category: str = "scholarship"
    bank_name: str = ""
    student_name: str = ""
    class_name: str = ""
    fee_term: str = ""
    remarks: str = ""
    source_record_id: str | None = None
    error_message: str = ""
    excluded: bool = False


def normalize_cheque_category(raw: str | None) -> str:
    val = (raw or "").strip().lower().replace("/", "_").replace("-", "_").replace(" ", "_")
    if not val:
        return "scholarship"
    aliases = {
        "scholarship": "scholarship",
        "institution": "institution",
        "college": "institution",
        "school": "institution",
        "institution_college_fee": "institution",
        "fee": "institution",
        "book_stationery": "book_stationery",
        "book_&_stationery": "book_stationery",
        "books_stationery": "book_stationery",
        "self": "self",
        "member": "member",
        "salary": "salary",
        "rent": "rent",
        "fd": "fd",
        "fixed_deposit": "fd",
        "other": "other",
    }
    if val in aliases:
        return aliases[val]
    raise ChequeError(
        f"Unsupported cheque category '{raw}'. "
        "Allowed: Scholarship, Institution/College Fee, Self, Member, Salary, Rent, Fixed Deposit, Other."
    )


def default_crossing_for_category(category: str) -> bool:
    """Do NOT force Account Payee crossing for Self or Member cheques."""
    return category not in NON_FORCED_CROSSING_CATEGORIES


def guess_cheque_column_mapping(headers: list[str]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    lowered = {h: h.lower().replace("_", " ").replace("-", " ").strip() for h in headers}
    rules: tuple[tuple[str, tuple[str, ...]], ...] = (
        ("cheque_number", ("cheque no", "cheque number", "chq no", "check no", "chq")),
        ("cheque_date", ("cheque date", "date", "txn date")),
        ("payee_name", ("payee", "payee name", "name", "favouring", "institution")),
        ("amount", ("amount", "amt", "rupees", "value")),
        ("cheque_category", ("category", "type", "payment type")),
        ("bank_name", ("bank name", "bank")),
        ("student_name", ("student name", "student")),
        ("class_name", ("class", "course", "std", "grade")),
        ("fee_term", ("fee term", "term", "semester")),
        ("remarks", ("remarks", "notes", "description")),
        ("source_record_id", ("source id", "record id", "sms id", "id")),
    )
    used: set[str] = set()
    for target, keywords in rules:
        for h in headers:
            if h in used:
                continue
            hl = lowered[h]
            if any(kw == hl or kw in hl for kw in keywords):
                mapping[target] = h
                used.add(h)
                break
    return mapping


def parse_cheque_date(cheque_date: str) -> date:
    """Parse a stored cheque date strictly (ISO YYYY-MM-DD or DD-MM-YYYY / DD/MM/YYYY).

    Never falls back to today's date. Raises ValueError if missing or invalid.
    """
    raw = (cheque_date or "").strip()
    if not raw:
        raise ValueError("Cheque date is missing.")
    for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    raise ValueError(f"Invalid cheque date '{cheque_date}'. Expected YYYY-MM-DD or DD-MM-YYYY.")


def parse_cheque_date_digits(cheque_date: str) -> dict[str, str]:
    """Return individual single-character date digit fields for cheque stationery."""
    dt = parse_cheque_date(cheque_date)
    dd = f"{dt.day:02d}"
    mm = f"{dt.month:02d}"
    yyyy = f"{dt.year:04d}"
    return {
        "date_d1": dd[0],
        "date_d2": dd[1],
        "date_m1": mm[0],
        "date_m2": mm[1],
        "date_y1": yyyy[0],
        "date_y2": yyyy[1],
        "date_y3": yyyy[2],
        "date_y4": yyyy[3],
        "d1": dd[0],
        "d2": dd[1],
        "m1": mm[0],
        "m2": mm[1],
        "y1": yyyy[0],
        "y2": yyyy[1],
        "y3": yyyy[2],
        "y4": yyyy[3],
    }


def build_cheque_front_field_data(cheque: ChequeRecord, *, date_format: str = "dd-MM-yyyy") -> dict[str, str]:
    """Map a ChequeRecord to Cheque Front (213.5 × 94 mm) template field keys.

    Both preview and production printing use this single centralized mapping.
    Missing optional values return empty strings (never designer sample text).
    """
    try:
        dt = parse_cheque_date(cheque.cheque_date)
        py_fmt = date_format.replace("yyyy", "%Y").replace("MM", "%m").replace("dd", "%d")
        formatted_date = dt.strftime(py_fmt)
        digit_fields = parse_cheque_date_digits(cheque.cheque_date)
    except ValueError:
        formatted_date = ""
        digit_fields = {
            k: ""
            for k in (
                "date_d1", "date_d2", "date_m1", "date_m2",
                "date_y1", "date_y2", "date_y3", "date_y4",
                "d1", "d2", "m1", "m2", "y1", "y2", "y3", "y4",
            )
        }

    wrapped = wrap_payee_name(cheque.payee_name)
    crossing_text = "A/C PAYEE ONLY" if cheque.crossing_enabled else ""
    result = {
        "payee": wrapped.line1,
        "payee_line_1": wrapped.line1,
        "payee_copy": wrapped.line2,
        "payee_line_2": wrapped.line2,
        "paid_to": cheque.payee_name,
        "donor_name": cheque.payee_name,
        "date": formatted_date,
        "amount_digits": format_paise_indian(cheque.amount_paise, include_symbol=False),
        "amount_words": cheque.amount_words,
        "crossing_mark": crossing_text,
        "cheque_number": cheque.cheque_number,
        "bank_name": cheque.bank_name or "",
        "remarks": cheque.remarks or "",
        "description": cheque.remarks or "",
    }
    result.update(digit_fields)
    return result


def build_cheque_back_field_data(cheque: ChequeRecord) -> dict[str, str]:
    """Map a ChequeRecord to Cheque Reverse (213.5 × 94 mm) template field keys.

    Scholarship/student details are ONLY emitted for Scholarship / Institution categories.
    """
    if not cheque.is_scholarship_related:
        return {
            "student_name": "",
            "class_name": "",
            "fee_term": "",
            "remarks": cheque.remarks,
            "description": cheque.remarks,
        }
    combined_remarks = " | ".join(p for p in (cheque.fee_term, cheque.remarks) if p)
    return {
        "student_name": cheque.student_name,
        "class_name": cheque.class_name,
        "fee_term": cheque.fee_term,
        "remarks": combined_remarks,
        "description": combined_remarks,
    }


class ChequeService:
    """Service layer for Phase 6 Cheque Books, Cheques, CSV Import & Print Lifecycle."""

    def __init__(self, db: DatabaseManager, audit: AuditService, financial_integration=None) -> None:
        self.db = db
        self.audit = audit
        self.financial_integration = financial_integration

    # ------------------------------------------------------------------
    # Cheque Books
    # ------------------------------------------------------------------
    def create_cheque_book(
        self,
        actor: AuthenticatedUser,
        *,
        bank_name: str,
        account_label: str,
        starting_number: str,
        ending_number: str,
        low_leaf_threshold: int = 5,
        notes: str = "",
    ) -> ChequeBookRecord:
        actor.require_permission(PERM_DATA_WRITE)
        start_s = (starting_number or "").strip()
        end_s = (ending_number or "").strip()
        if not start_s.isdigit() or not end_s.isdigit():
            raise ChequeError("Starting and ending cheque numbers must contain digits only.")
        start_n, end_n = int(start_s), int(end_s)
        if end_n < start_n:
            raise ChequeError("Ending cheque number must be greater than or equal to starting number.")

        with self.db.session_scope() as session:
            res = session.execute(
                text(
                    "INSERT INTO cheque_books "
                    "(bank_name, account_label, starting_number, ending_number, next_number, "
                    " low_leaf_threshold, status, notes, is_active) "
                    "VALUES (:bank, :acct, :start, :end, :next_n, :thresh, 'active', :notes, 1);"
                ),
                {
                    "bank": (bank_name or "").strip(),
                    "acct": (account_label or "").strip(),
                    "start": start_s,
                    "end": end_s,
                    "next_n": start_s,
                    "thresh": max(1, int(low_leaf_threshold)),
                    "notes": (notes or "").strip() or None,
                },
            )
            book_id = int(res.lastrowid)  # type: ignore[arg-type]

        self.audit.log_event(
            action="cheque_book_created",
            user_id=actor.id,
            entity_type="cheque_book",
            entity_id=book_id,
            details={"bank_name": bank_name, "range": f"{start_s}-{end_s}"},
        )
        return self.get_cheque_book(actor, book_id)

    def list_cheque_books(self, actor: AuthenticatedUser) -> list[ChequeBookRecord]:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT id, COALESCE(bank_name,''), COALESCE(account_label,''), "
                    "       starting_number, ending_number, COALESCE(next_number, starting_number), "
                    "       COALESCE(low_leaf_threshold, 5), COALESCE(status, 'active'), "
                    "       COALESCE(notes, ''), is_active "
                    "FROM cheque_books ORDER BY id DESC;"
                )
            ).fetchall()
        return [self._hydrate_book(r) for r in rows]

    def get_cheque_book(self, actor: AuthenticatedUser, book_id: int) -> ChequeBookRecord:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT id, COALESCE(bank_name,''), COALESCE(account_label,''), "
                    "       starting_number, ending_number, COALESCE(next_number, starting_number), "
                    "       COALESCE(low_leaf_threshold, 5), COALESCE(status, 'active'), "
                    "       COALESCE(notes, ''), is_active "
                    "FROM cheque_books WHERE id = :id;"
                ),
                {"id": book_id},
            ).fetchone()
        if row is None:
            raise ChequeError(f"Cheque book #{book_id} not found.")
        return self._hydrate_book(row)

    def _hydrate_book(self, r) -> ChequeBookRecord:
        book_id = int(r[0])
        start_s, end_s = str(r[3]), str(r[4])
        total = (int(end_s) - int(start_s) + 1) if start_s.isdigit() and end_s.isdigit() else 0
        with self.db.session_scope() as session:
            used = int(
                session.execute(
                    text(
                        "SELECT COUNT(DISTINCT cheque_number) FROM cheques "
                        "WHERE cheque_book_id = :bid AND status = 'issued' AND COALESCE(lifecycle_status,'draft') != 'cancelled';"
                    ),
                    {"bid": book_id},
                ).scalar_one()
            )
            cancelled = int(
                session.execute(
                    text(
                        "SELECT COUNT(DISTINCT cheque_number) FROM cheques "
                        "WHERE cheque_book_id = :bid AND COALESCE(lifecycle_status,'draft') = 'cancelled';"
                    ),
                    {"bid": book_id},
                ).scalar_one()
            )
        remaining = max(0, total - used - cancelled)
        thresh = int(r[6])
        return ChequeBookRecord(
            id=book_id,
            bank_name=str(r[1]),
            account_label=str(r[2]),
            starting_number=start_s,
            ending_number=end_s,
            next_number=str(r[5]),
            low_leaf_threshold=thresh,
            status=str(r[7]),
            notes=str(r[8]),
            is_active=bool(r[9]),
            total_leaves=total,
            used_leaves=used,
            cancelled_leaves=cancelled,
            remaining_leaves=remaining,
            is_low_leaves=remaining <= thresh,
        )

    def _advance_book_next_number(self, session, book_id: int, used_number: str) -> None:
        row = session.execute(
            text("SELECT starting_number, ending_number FROM cheque_books WHERE id = :id;"),
            {"id": book_id},
        ).fetchone()
        if row is None or not used_number.isdigit():
            return
        width = len(str(row[0]))
        end_n = int(str(row[1]))
        next_n = int(used_number) + 1
        if next_n > end_n:
            session.execute(
                text("UPDATE cheque_books SET next_number = :nn, status = 'exhausted' WHERE id = :id;"),
                {"nn": str(end_n).zfill(width), "id": book_id},
            )
        else:
            session.execute(
                text("UPDATE cheque_books SET next_number = :nn WHERE id = :id;"),
                {"nn": str(next_n).zfill(width), "id": book_id},
            )

    # ------------------------------------------------------------------
    # Cheque CRUD & Lifecycle
    # ------------------------------------------------------------------
    def create_cheque(
        self,
        actor: AuthenticatedUser,
        *,
        cheque_number: str,
        cheque_date: str,
        payee_name: str,
        amount_paise: int,
        cheque_category: str,
        crossing_enabled: bool | None = None,
        cheque_book_id: int | None = None,
        bank_name: str = "",
        account_label: str = "",
        student_name: str = "",
        class_name: str = "",
        fee_term: str = "",
        remarks: str = "",
        voucher_ref: str = "",
        source_record_id: str | None = None,
        source_type: str = "manual",
        import_batch_id: int | None = None,
    ) -> ChequeRecord:
        actor.require_permission(PERM_DATA_WRITE)
        clean_no = (cheque_number or "").strip()
        if not clean_no:
            raise ChequeError("Cheque number is required.")
        iso_date = parse_donation_date(cheque_date)
        clean_payee = (payee_name or "").strip()
        if not clean_payee:
            raise ChequeError("Payee name is required.")
        if not isinstance(amount_paise, int) or amount_paise <= 0:
            raise ChequeError("Cheque amount must be greater than zero.")

        cat = normalize_cheque_category(cheque_category)
        pay_type = _CATEGORY_TO_PAYMENT_TYPE[cat]
        cross = default_crossing_for_category(cat) if crossing_enabled is None else bool(crossing_enabled)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            if cheque_book_id is not None:
                bk = session.execute(
                    text("SELECT starting_number, ending_number FROM cheque_books WHERE id = :bid;"),
                    {"bid": cheque_book_id},
                ).fetchone()
                if bk is None:
                    raise ChequeError(f"Cheque book #{cheque_book_id} not found.")
                s_no, e_no = str(bk[0]), str(bk[1])
                if s_no.isdigit() and e_no.isdigit() and clean_no.isdigit():
                    if not (int(s_no) <= int(clean_no) <= int(e_no)):
                        raise ChequeError(
                            f"Cheque number '{clean_no}' is outside the cheque book range ({s_no}–{e_no})."
                        )

            # Duplicate cheque number prevention.
            dup = session.execute(
                text(
                    "SELECT id FROM cheques WHERE cheque_number = :cno "
                    "AND (cheque_book_id IS :bid OR cheque_book_id = :bid OR (:bid IS NULL AND cheque_book_id IS NULL)) "
                    "LIMIT 1;"
                ),
                {"cno": clean_no, "bid": cheque_book_id},
            ).fetchone()
            if dup is not None:
                raise ChequeError(f"Duplicate cheque number '{clean_no}'.")

            res = session.execute(
                text(
                    "INSERT INTO cheques "
                    "(cheque_book_id, cheque_number, cheque_date, payee_name, amount_paise, "
                    " payment_type, cheque_category, crossing_enabled, bank_name, account_label, "
                    " student_name, class_name, fee_term, remarks, reverse_remarks, voucher_ref, "
                    " source_record_id, source_type, import_batch_id, status, lifecycle_status, "
                    " created_by, created_at, updated_at) "
                    "VALUES (:bid, :cno, :cdate, :payee, :paise, :ptype, :cat, :cross, :bank, :acct, "
                    "        :student, :cls, :term, :remarks, :remarks, :vref, :sid, :stype, :imp_id, "
                    "        'draft', 'draft', :uid, :now, :now);"
                ),
                {
                    "bid": cheque_book_id,
                    "cno": clean_no,
                    "cdate": iso_date,
                    "payee": clean_payee,
                    "paise": amount_paise,
                    "ptype": pay_type,
                    "cat": cat,
                    "cross": 1 if cross else 0,
                    "bank": (bank_name or "").strip() or None,
                    "acct": (account_label or "").strip() or None,
                    "student": (student_name or "").strip() or None,
                    "cls": (class_name or "").strip() or None,
                    "term": (fee_term or "").strip() or None,
                    "remarks": (remarks or "").strip() or None,
                    "vref": (voucher_ref or "").strip() or None,
                    "sid": (source_record_id or "").strip() or None,
                    "stype": source_type if source_type in ("manual", "csv_import") else "manual",
                    "imp_id": import_batch_id,
                    "uid": actor.id,
                    "now": now,
                },
            )
            cheque_id = int(res.lastrowid)  # type: ignore[arg-type]
            if cheque_book_id is not None:
                self._advance_book_next_number(session, cheque_book_id, clean_no)

        self.audit.log_event(
            action="cheque_created",
            user_id=actor.id,
            entity_type="cheque",
            entity_id=cheque_id,
            details={"cheque_number": clean_no, "payee_name": clean_payee, "amount_paise": amount_paise, "category": cat},
        )
        return self.get_cheque(actor, cheque_id)

    def update_cheque(
        self,
        actor: AuthenticatedUser,
        cheque_id: int,
        *,
        cheque_date: str,
        payee_name: str,
        amount_paise: int,
        cheque_category: str,
        crossing_enabled: bool,
        bank_name: str = "",
        account_label: str = "",
        student_name: str = "",
        class_name: str = "",
        fee_term: str = "",
        remarks: str = "",
        voucher_ref: str = "",
    ) -> ChequeRecord:
        actor.require_permission(PERM_DATA_WRITE)
        iso_date = parse_donation_date(cheque_date)
        clean_payee = (payee_name or "").strip()
        if not clean_payee:
            raise ChequeError("Payee name is required.")
        if amount_paise <= 0:
            raise ChequeError("Cheque amount must be greater than zero.")
        cat = normalize_cheque_category(cheque_category)
        pay_type = _CATEGORY_TO_PAYMENT_TYPE[cat]
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT lifecycle_status FROM cheques WHERE id = :id;"),
                {"id": cheque_id},
            ).fetchone()
            if row is None:
                raise ChequeError(f"Cheque #{cheque_id} not found.")
            if str(row[0]) == "cancelled":
                raise ChequeError("Cancelled cheques cannot be edited.")

            session.execute(
                text(
                    "UPDATE cheques SET cheque_date = :cdate, payee_name = :payee, amount_paise = :paise, "
                    "payment_type = :ptype, cheque_category = :cat, crossing_enabled = :cross, "
                    "bank_name = :bank, account_label = :acct, student_name = :student, class_name = :cls, "
                    "fee_term = :term, remarks = :remarks, reverse_remarks = :remarks, voucher_ref = :vref, "
                    "updated_at = :now WHERE id = :id;"
                ),
                {
                    "id": cheque_id,
                    "cdate": iso_date,
                    "payee": clean_payee,
                    "paise": amount_paise,
                    "ptype": pay_type,
                    "cat": cat,
                    "cross": 1 if crossing_enabled else 0,
                    "bank": (bank_name or "").strip() or None,
                    "acct": (account_label or "").strip() or None,
                    "student": (student_name or "").strip() or None,
                    "cls": (class_name or "").strip() or None,
                    "term": (fee_term or "").strip() or None,
                    "remarks": (remarks or "").strip() or None,
                    "vref": (voucher_ref or "").strip() or None,
                    "now": now,
                },
            )

        self.audit.log_event(
            action="cheque_updated",
            user_id=actor.id,
            entity_type="cheque",
            entity_id=cheque_id,
            details={"payee_name": clean_payee, "amount_paise": amount_paise, "category": cat},
        )
        return self.get_cheque(actor, cheque_id)

    def set_lifecycle_status(self, actor: AuthenticatedUser, cheque_id: int, new_status: str) -> ChequeRecord:
        actor.require_permission(PERM_DATA_WRITE)
        if new_status not in ("draft", "ready", "issued"):
            raise ChequeError(f"Unsupported manual lifecycle transition to '{new_status}'.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            if new_status == "issued":
                row = session.execute(
                    text(
                        "SELECT status, lifecycle_status, cheque_number, cheque_date, payee_name, "
                        "       amount_paise, cheque_category, remarks "
                        "FROM cheques WHERE id = :id;"
                    ),
                    {"id": cheque_id},
                ).fetchone()
                if row is None:
                    raise ChequeError(f"Cheque #{cheque_id} not found.")
                if str(row[1]) == "cancelled":
                    raise ChequeError("Cannot issue a cancelled cheque.")
                if str(row[0]) == "issued":
                    raise ChequeError(f"Cheque {row[2]} is already marked as Issued.")
                session.execute(
                    text("UPDATE cheques SET status = 'issued', updated_at = :now WHERE id = :id;"),
                    {"id": cheque_id, "now": now},
                )
                if self.financial_integration is not None:
                    self.financial_integration.post_cheque_issued(
                        actor,
                        cheque_id=cheque_id,
                        tx_date=str(row[3]),
                        amount_paise=int(row[5]),
                        cheque_category=str(row[6]),
                        description=(str(row[7]) if row[7] else "").strip()
                        or f"Cheque #{row[2]} to {row[4]}",
                        session=session,
                    )
            else:
                session.execute(
                    text("UPDATE cheques SET lifecycle_status = :st, updated_at = :now WHERE id = :id;"),
                    {"id": cheque_id, "st": new_status, "now": now},
                )
        if new_status == "issued":
            self.audit.log_event(
                action="cheque_issued",
                user_id=actor.id,
                entity_type="cheque",
                entity_id=cheque_id,
            )
        return self.get_cheque(actor, cheque_id)

    def mark_cheque_printed(
        self,
        actor: AuthenticatedUser,
        cheque_id: int,
        *,
        side: str,  # 'front' | 'back'
        is_reprint: bool = False,
        reprint_reason: str = "",
    ) -> ChequeRecord:
        if is_reprint and not (reprint_reason or "").strip():
            raise ChequeError("Reprint reason is required.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        col_count = "print_count_front" if side == "front" else "print_count_back"
        col_at = "last_printed_front_at" if side == "front" else "last_printed_back_at"
        new_life = "reprinted" if is_reprint else "printed"
        with self.db.session_scope() as session:
            session.execute(
                text(
                    f"UPDATE cheques SET {col_count} = COALESCE({col_count}, 0) + 1, "
                    f"{col_at} = :now, lifecycle_status = :life, updated_at = :now "
                    "WHERE id = :id;"
                ),
                {"id": cheque_id, "now": now, "life": new_life},
            )
        self.audit.log_event(
            action="cheque_reprinted" if is_reprint else "cheque_printed",
            user_id=actor.id,
            entity_type="cheque",
            entity_id=cheque_id,
            details={"side": side, "reason": reprint_reason or None},
        )
        return self.get_cheque(actor, cheque_id)

    def cancel_cheque(self, actor: AuthenticatedUser, cheque_id: int, *, reason: str) -> ChequeRecord:
        actor.require_permission(PERM_DATA_WRITE)
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ChequeError("Cancellation reason is required.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT lifecycle_status, cheque_number, cleared_date FROM cheques WHERE id = :id;"),
                {"id": cheque_id},
            ).fetchone()
            if row is None:
                raise ChequeError(f"Cheque #{cheque_id} not found.")
            if str(row[0]) == "cancelled":
                raise ChequeError("Cheque is already cancelled.")
            if row[2] is not None and str(row[2]).strip():
                raise ChequeError(
                    "Cleared cheques cannot be cancelled directly. Use a proper correction/BR workflow."
                )
            cno = str(row[1])
            session.execute(
                text(
                    "UPDATE cheques SET status = 'cancelled', lifecycle_status = 'cancelled', "
                    "cancel_reason = :reason, cancelled_at = :now, cancelled_by = :uid, updated_at = :now "
                    "WHERE id = :id;"
                ),
                {"id": cheque_id, "reason": clean_reason, "now": now, "uid": actor.id},
            )
            if self.financial_integration is not None:
                self.financial_integration.cancel_issued_cheque(
                    actor,
                    cheque_id=cheque_id,
                    reason=clean_reason,
                    session=session,
                )
        self.audit.log_event(
            action="cheque_cancelled",
            user_id=actor.id,
            entity_type="cheque",
            entity_id=cheque_id,
            details={"cheque_number": cno, "reason": clean_reason},
        )
        return self.get_cheque(actor, cheque_id)

    def delete_cheque(
        self,
        actor: AuthenticatedUser,
        cheque_id: int,
        *,
        reason: str,
    ) -> dict[str, Any]:
        """Permanently delete an eligible never-printed, unlinked cheque (Administrator only).

        Blocks deletion and directs the user to Cancel Cheque instead if the cheque has:
        - front or reverse print history,
        - a linked voucher (`vouchers.cheque_id` or non-empty `voucher_ref`), or
        - linked CSV import history (`cheque_import_rows`).

        Does NOT renumber or rewind cheque book leaves silently.
        """
        actor.require_permission(PERM_CHEQUES_DELETE)
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise ChequeError("A deletion reason is required.")

        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT id, cheque_number, cheque_date, payee_name, amount_paise, "
                    "       COALESCE(cheque_category, payment_type), lifecycle_status, "
                    "       COALESCE(print_count_front,0), COALESCE(print_count_back,0), "
                    "       COALESCE(voucher_ref,''), cheque_book_id "
                    "FROM cheques WHERE id = :id;"
                ),
                {"id": cheque_id},
            ).fetchone()
            if row is None:
                raise ChequeError(f"Cheque #{cheque_id} not found.")

            cheque_number = str(row[1])
            cheque_date = str(row[2])
            payee_name = str(row[3])
            amount_paise = int(row[4])
            category = str(row[5])
            lifecycle = str(row[6])
            pf = int(row[7])
            pb = int(row[8])
            voucher_ref = str(row[9])
            book_id = int(row[10]) if row[10] is not None else None

            print_jobs = int(
                session.execute(
                    text(
                        "SELECT COUNT(*) FROM print_jobs "
                        "WHERE document_type IN ('cheque_front','cheque_back') AND document_id = :id;"
                    ),
                    {"id": cheque_id},
                ).scalar_one()
            )
            if pf > 0 or pb > 0 or print_jobs > 0:
                raise ChequeError(
                    f"Cannot permanently delete cheque '{cheque_number}' because it has front/reverse "
                    "print history. Use 'Cancel Cheque' instead."
                )

            linked_vouchers = int(
                session.execute(
                    text("SELECT COUNT(*) FROM vouchers WHERE cheque_id = :id;"),
                    {"id": cheque_id},
                ).scalar_one()
            )
            if linked_vouchers > 0 or voucher_ref.strip():
                raise ChequeError(
                    f"Cannot permanently delete cheque '{cheque_number}' because it is linked to "
                    "a voucher. Use 'Cancel Cheque' instead."
                )

            import_links = int(
                session.execute(
                    text("SELECT COUNT(*) FROM cheque_import_rows WHERE cheque_id = :id;"),
                    {"id": cheque_id},
                ).scalar_one()
            )
            if import_links > 0:
                raise ChequeError(
                    f"Cannot permanently delete cheque '{cheque_number}' because it is linked to "
                    "CSV import history. Use 'Cancel Cheque' instead."
                )

            session.execute(text("DELETE FROM cheques WHERE id = :id;"), {"id": cheque_id})

        details = {
            "cheque_id": cheque_id,
            "cheque_number": cheque_number,
            "cheque_date": cheque_date,
            "payee_name": payee_name,
            "amount_paise": amount_paise,
            "category": category,
            "previous_lifecycle_status": lifecycle,
            "cheque_book_id": book_id,
            "reason": clean_reason,
            "deleted_by": actor.username,
        }
        self.audit.log_event(
            action="cheque_deleted",
            user_id=actor.id,
            entity_type="cheque",
            entity_id=cheque_id,
            details=details,
        )
        return details

    # ------------------------------------------------------------------
    # Queries & Dashboard
    # ------------------------------------------------------------------
    def get_cheque(self, actor: AuthenticatedUser, cheque_id: int) -> ChequeRecord:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            r = session.execute(
                text(
                    "SELECT id, cheque_book_id, cheque_number, cheque_date, payee_name, amount_paise, "
                    "       payment_type, COALESCE(cheque_category, payment_type), crossing_enabled, "
                    "       COALESCE(bank_name,''), COALESCE(account_label,''), COALESCE(student_name,''), "
                    "       COALESCE(class_name,''), COALESCE(fee_term,''), COALESCE(remarks,''), "
                    "       COALESCE(voucher_ref,''), source_record_id, COALESCE(source_type,'manual'), "
                    "       import_batch_id, status, COALESCE(lifecycle_status,'draft'), "
                    "       COALESCE(print_count_front,0), COALESCE(print_count_back,0), "
                    "       last_printed_front_at, last_printed_back_at, cancel_reason, created_at "
                    "FROM cheques WHERE id = :id;"
                ),
                {"id": cheque_id},
            ).fetchone()
        if r is None:
            raise ChequeError(f"Cheque #{cheque_id} not found.")
        return self._row_to_record(r)

    def search_cheques(
        self,
        actor: AuthenticatedUser,
        *,
        query: str = "",
        category: str | None = None,
        bank_name: str | None = None,
        lifecycle_status: str | None = None,
        date_from: str | None = None,
        date_to: str | None = None,
        limit: int = 500,
    ) -> list[ChequeRecord]:
        actor.require_permission(PERM_DATA_READ)
        clauses: list[str] = []
        params: dict[str, Any] = {"limit": max(1, min(int(limit), 2000))}
        if query.strip():
            clauses.append(
                "(LOWER(cheque_number) LIKE :q OR LOWER(payee_name) LIKE :q "
                "OR LOWER(COALESCE(student_name,'')) LIKE :q OR LOWER(COALESCE(remarks,'')) LIKE :q)"
            )
            params["q"] = f"%{query.strip().lower()}%"
        if category:
            clauses.append("COALESCE(cheque_category, payment_type) = :cat")
            params["cat"] = category
        if bank_name:
            clauses.append("LOWER(COALESCE(bank_name,'')) LIKE :bank")
            params["bank"] = f"%{bank_name.strip().lower()}%"
        if lifecycle_status:
            clauses.append("COALESCE(lifecycle_status, 'draft') = :lstat")
            params["lstat"] = lifecycle_status
        if date_from:
            clauses.append("cheque_date >= :dfrom")
            params["dfrom"] = date_from
        if date_to:
            clauses.append("cheque_date <= :dto")
            params["dto"] = date_to

        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT id, cheque_book_id, cheque_number, cheque_date, payee_name, amount_paise, "
                    "       payment_type, COALESCE(cheque_category, payment_type), crossing_enabled, "
                    "       COALESCE(bank_name,''), COALESCE(account_label,''), COALESCE(student_name,''), "
                    "       COALESCE(class_name,''), COALESCE(fee_term,''), COALESCE(remarks,''), "
                    "       COALESCE(voucher_ref,''), source_record_id, COALESCE(source_type,'manual'), "
                    "       import_batch_id, status, COALESCE(lifecycle_status,'draft'), "
                    "       COALESCE(print_count_front,0), COALESCE(print_count_back,0), "
                    "       last_printed_front_at, last_printed_back_at, cancel_reason, created_at "
                    f"FROM cheques {where_sql} "
                    "ORDER BY cheque_date DESC, id DESC LIMIT :limit;"
                ),
                params,
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def get_dashboard_stats(self, actor: AuthenticatedUser) -> ChequeDashboardStats:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT COALESCE(lifecycle_status,'draft'), COUNT(*), COALESCE(SUM(amount_paise), 0) "
                    "FROM cheques GROUP BY COALESCE(lifecycle_status,'draft');"
                )
            ).fetchall()
            iss_row = session.execute(
                text(
                    "SELECT "
                    "  COALESCE(SUM(CASE WHEN COALESCE(lifecycle_status,'draft') != 'cancelled' "
                    "    AND (status = 'issued' OR COALESCE(lifecycle_status,'draft') = 'issued') "
                    "    AND COALESCE(cleared_date, '') = '' "
                    "    AND COALESCE(lifecycle_status,'draft') != 'cleared' THEN 1 ELSE 0 END), 0), "
                    "  COALESCE(SUM(CASE WHEN COALESCE(lifecycle_status,'draft') != 'cancelled' "
                    "    AND (COALESCE(cleared_date, '') != '' OR COALESCE(lifecycle_status,'draft') = 'cleared') "
                    "    THEN 1 ELSE 0 END), 0) "
                    "FROM cheques;"
                )
            ).fetchone()
        counts = {str(r[0]): int(r[1]) for r in rows}
        total_cnt = sum(counts.values())
        total_amt = sum(int(r[2]) for r in rows if str(r[0]) != "cancelled")
        issued_cnt = int(iss_row[0] or 0) if iss_row else 0
        cleared_cnt = int(iss_row[1] or 0) if iss_row else 0
        books = self.list_cheque_books(actor)
        low_books = [b for b in books if b.is_active and b.is_low_leaves]
        return ChequeDashboardStats(
            total_count=total_cnt,
            draft_count=counts.get("draft", 0),
            ready_count=counts.get("ready", 0),
            printed_count=counts.get("issued", 0) + counts.get("printed", 0) + counts.get("reprinted", 0),
            cancelled_count=counts.get("cancelled", 0),
            total_amount_paise=total_amt,
            low_leaf_books=low_books,
            issued_count=issued_cnt,
            cleared_count=cleared_cnt,
        )

    # ------------------------------------------------------------------
    # Scholarship CSV Import (reuses load_csv_preview)
    # ------------------------------------------------------------------
    def stage_csv_rows(
        self,
        actor: AuthenticatedUser,
        preview: CsvPreview,
        column_mapping: dict[str, str],
    ) -> list[StagedChequeRow]:
        actor.require_permission(PERM_DATA_WRITE)
        for req in ("cheque_number", "cheque_date", "payee_name", "amount"):
            if not column_mapping.get(req):
                raise ChequeError("Map Cheque Number, Cheque Date, Payee Name, and Amount first.")

        with self.db.session_scope() as session:
            existing_nos = {
                str(r[0]) for r in session.execute(text("SELECT cheque_number FROM cheques;")).fetchall()
            }
            existing_sids = {
                str(r[0])
                for r in session.execute(
                    text("SELECT source_record_id FROM cheques WHERE source_record_id IS NOT NULL;")
                ).fetchall()
            }

        seen_nos: set[str] = set()
        seen_sids: set[str] = set()
        staged: list[StagedChequeRow] = []

        for idx, raw in enumerate(preview.rows, start=1):
            def _val(target: str) -> str:
                col = column_mapping.get(target, "")
                return raw.get(col, "").strip() if col else ""

            row = StagedChequeRow(
                row_number=idx,
                raw=raw,
                status="valid",
                cheque_number=_val("cheque_number"),
                payee_name=_val("payee_name"),
                bank_name=_val("bank_name"),
                student_name=_val("student_name"),
                class_name=_val("class_name"),
                fee_term=_val("fee_term"),
                remarks=_val("remarks"),
                source_record_id=_val("source_record_id") or None,
            )
            errors: list[str] = []
            if not row.cheque_number:
                errors.append("Missing cheque number")
            if not row.payee_name:
                errors.append("Missing payee name")
            try:
                row.cheque_date = parse_donation_date(_val("cheque_date"))
            except Exception as exc:
                errors.append(str(exc))
            try:
                paise = rupees_to_paise(_val("amount"))
                if paise <= 0:
                    errors.append("Amount must be greater than zero")
                row.amount_paise = paise
            except ValueError as exc:
                errors.append(str(exc))
            try:
                row.cheque_category = normalize_cheque_category(_val("cheque_category"))
            except ChequeError as exc:
                errors.append(str(exc))

            if errors:
                row.status = "invalid"
                row.error_message = "; ".join(errors)
                staged.append(row)
                continue

            if (
                row.cheque_number in existing_nos
                or row.cheque_number in seen_nos
                or (row.source_record_id and (row.source_record_id in existing_sids or row.source_record_id in seen_sids))
            ):
                row.status = "duplicate"
                row.error_message = f"Duplicate cheque number '{row.cheque_number}' or source ID"
            else:
                seen_nos.add(row.cheque_number)
                if row.source_record_id:
                    seen_sids.add(row.source_record_id)
            staged.append(row)
        return staged

    def commit_csv_import(
        self,
        actor: AuthenticatedUser,
        preview: CsvPreview,
        column_mapping: dict[str, str],
        staged_rows: list[StagedChequeRow],
    ) -> ImportBatchSummary:
        actor.require_permission(PERM_DATA_WRITE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        accepted = rejected = duplicates = 0

        with self.db.session_scope() as session:
            res = session.execute(
                text(
                    "INSERT INTO import_batches "
                    "(source_file_name, source_module, imported_at, total_rows, accepted_rows, "
                    " rejected_rows, duplicate_rows, status, imported_by, file_sha256, column_mapping_json) "
                    "VALUES (:fname, 'cheques', :now, :total, 0, 0, 0, 'completed', :uid, :sha, :mapping);"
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
                cheque_id: int | None = None
                if srow.excluded:
                    row_status = "excluded"
                    rejected += 1
                elif srow.status == "invalid":
                    row_status = "rejected"
                    rejected += 1
                elif srow.status == "duplicate":
                    row_status = "duplicate"
                    duplicates += 1
                else:
                    pay_type = _CATEGORY_TO_PAYMENT_TYPE[srow.cheque_category]
                    cross = 1 if default_crossing_for_category(srow.cheque_category) else 0
                    c_res = session.execute(
                        text(
                            "INSERT INTO cheques "
                            "(cheque_number, cheque_date, payee_name, amount_paise, payment_type, "
                            " cheque_category, crossing_enabled, bank_name, student_name, class_name, "
                            " fee_term, remarks, reverse_remarks, source_record_id, source_type, "
                            " import_batch_id, status, lifecycle_status, created_by, created_at, updated_at) "
                            "VALUES (:cno, :cdate, :payee, :paise, :ptype, :cat, :cross, :bank, "
                            "        :student, :cls, :term, :remarks, :remarks, :sid, 'csv_import', "
                            "        :batch_id, 'draft', 'draft', :uid, :now, :now);"
                        ),
                        {
                            "cno": srow.cheque_number,
                            "cdate": srow.cheque_date,
                            "payee": srow.payee_name,
                            "paise": srow.amount_paise,
                            "ptype": pay_type,
                            "cat": srow.cheque_category,
                            "cross": cross,
                            "bank": srow.bank_name or None,
                            "student": srow.student_name or None,
                            "cls": srow.class_name or None,
                            "term": srow.fee_term or None,
                            "remarks": srow.remarks or None,
                            "sid": srow.source_record_id,
                            "batch_id": batch_id,
                            "uid": actor.id,
                            "now": now,
                        },
                    )
                    cheque_id = int(c_res.lastrowid)  # type: ignore[arg-type]
                    row_status = "accepted"
                    accepted += 1

                session.execute(
                    text(
                        "INSERT INTO cheque_import_rows "
                        "(batch_id, row_number, raw_json, status, error_message, cheque_id, created_at) "
                        "VALUES (:bid, :rnum, :raw, :status, :err, :cid, :now);"
                    ),
                    {
                        "bid": batch_id,
                        "rnum": srow.row_number,
                        "raw": json.dumps(srow.raw, ensure_ascii=False),
                        "status": row_status,
                        "err": srow.error_message or None,
                        "cid": cheque_id,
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
            action="cheques_csv_imported",
            user_id=actor.id,
            entity_type="import_batch",
            entity_id=batch_id,
            details={
                "file_name": preview.file_name,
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
                    "FROM import_batches b LEFT JOIN users u ON u.id = b.imported_by "
                    "WHERE b.source_module = 'cheques' ORDER BY b.id DESC LIMIT :limit;"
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

    @staticmethod
    def _row_to_record(r) -> ChequeRecord:
        return ChequeRecord(
            id=int(r[0]),
            cheque_book_id=int(r[1]) if r[1] is not None else None,
            cheque_number=str(r[2]),
            cheque_date=str(r[3]),
            payee_name=str(r[4]),
            amount_paise=int(r[5]),
            payment_type=str(r[6]),
            cheque_category=str(r[7]),
            crossing_enabled=bool(r[8]),
            bank_name=str(r[9]),
            account_label=str(r[10]),
            student_name=str(r[11]),
            class_name=str(r[12]),
            fee_term=str(r[13]),
            remarks=str(r[14]),
            voucher_ref=str(r[15]),
            source_record_id=str(r[16]) if r[16] else None,
            source_type=str(r[17]),
            import_batch_id=int(r[18]) if r[18] is not None else None,
            status=str(r[19]),
            lifecycle_status=str(r[20]),
            print_count_front=int(r[21]),
            print_count_back=int(r[22]),
            last_printed_front_at=str(r[23]) if r[23] else None,
            last_printed_back_at=str(r[24]) if r[24] else None,
            cancel_reason=str(r[25]) if r[25] else None,
            created_at=str(r[26]),
        )
