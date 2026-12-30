"""Phase 7 Voucher Management service: Cash Payment (CP) & Bank Payment (BP) vouchers.

Both CP and BP share the single physical stationery layout: 190 × 126 mm (`payment_voucher`).
Uses atomic SQLite transactions for financial-year voucher numbering:
    CP/001, CP/002, ...
    BP/001, BP/002, ...
Reuses existing `vouchers`, `voucher_sequences`, and `expense_heads` tables from schema.sql.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

from sqlalchemy import text

from app.core.permissions import (
    PERM_DATA_READ,
    PERM_DATA_WRITE,
    PERM_VOUCHERS_DELETE,
    AuthenticatedUser,
)
from app.domain.amount_words import format_paise_indian, paise_to_words
from app.domain.templates import CATEGORY_DEFAULT_HEADINGS
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService
from app.services.donation_service import parse_donation_date

VOUCHER_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("CP", "Cash Payment Voucher (CP)"),
    ("BP", "Bank Payment Voucher (BP)"),
    ("CONTRA", "Contra Voucher (Contra)"),
    ("BR", "Bank Receipt Voucher (BR)"),
    ("OTHERS", "Other Voucher (OTH)"),
)
VOUCHER_CATEGORY_LABELS: dict[str, str] = dict(VOUCHER_CATEGORIES)

DESCRIPTION_PRESETS: tuple[tuple[str, str], ...] = (
    ("other", "Other (Manual Entry)"),
    ("honorarium", "Honorarium"),
    ("salary", "Salary"),
    ("rent", "Rent"),
    ("travel", "Travel / Conveyance"),
    ("reimbursement", "Reimbursement"),
)


def previous_month_label(iso_date: str) -> str:
    """Return 'Month YYYY' for the month immediately before ``iso_date``."""
    dt = date.fromisoformat(iso_date)
    if dt.month == 1:
        prev_year, prev_month = dt.year - 1, 12
    else:
        prev_year, prev_month = dt.year, dt.month - 1
    return date(prev_year, prev_month, 1).strftime("%B %Y")


def generate_voucher_description(
    preset_key: str,
    *,
    paid_to: str,
    voucher_date_iso: str,
    work_date_iso: str | None = None,
    month_period: str = "",
    details: str = "",
) -> str:
    """Generate a standardized CP/BP voucher description from a preset and real form values."""
    name = (paid_to or "").strip() or "{Paid To}"
    key = (preset_key or "other").strip().lower()

    if key == "honorarium":
        w_iso = (work_date_iso or voucher_date_iso).strip()
        try:
            w_dt = date.fromisoformat(w_iso)
            w_fmt = w_dt.strftime("%d-%m-%Y")
            weekday = w_dt.strftime("%A")
        except ValueError:
            w_fmt = w_iso
            weekday = ""
        day_part = f" ({weekday})" if weekday else ""
        return f"Honorarium paid to {name} for working on {w_fmt}{day_part}."

    if key == "salary":
        period = (month_period or "").strip() or previous_month_label(voucher_date_iso)
        return f"Salary paid to {name} for the month of {period}."

    if key == "rent":
        period = (month_period or "").strip() or previous_month_label(voucher_date_iso)
        return f"Rent paid to {name} for {period}."

    if key == "travel":
        det = (details or "").strip() or "{Purpose/Details}"
        return f"Travel/Conveyance expenses paid to {name} for {det}."

    if key == "reimbursement":
        det = (details or "").strip() or "{Purpose/Details}"
        return f"Reimbursement paid to {name} towards {det}."

    return ""


class VoucherError(ValueError):
    """Raised on voucher validation, duplicate cheque link, or cancellation errors."""


@dataclass(frozen=True)
class VoucherRecord:
    id: int
    financial_year: str
    category: str  # 'CP' | 'BP'
    sequence_number: int
    voucher_number: str
    voucher_type: str
    voucher_date: str
    payee_or_source: str
    amount_paise: int
    payment_mode: str
    payment_reference: str
    purpose: str
    expense_head_id: int | None
    expense_head_name: str
    cheque_id: int | None
    cheque_number: str
    status: str  # 'active' | 'voided'
    created_at: str

    @property
    def amount_display(self) -> str:
        return format_paise_indian(self.amount_paise)

    @property
    def amount_words(self) -> str:
        return paise_to_words(self.amount_paise)

    @property
    def heading_text(self) -> str:
        return CATEGORY_DEFAULT_HEADINGS.get(self.category, "PAYMENT VOUCHER")


@dataclass(frozen=True)
class VoucherDashboardStats:
    total_count: int
    cp_count: int
    bp_count: int
    cancelled_count: int
    cp_amount_paise: int
    bp_amount_paise: int


def compute_financial_year(iso_date: str, *, fy_start_month: int = 4) -> str:
    """Compute Indian financial year string (e.g. '2026-27') from an ISO date."""
    dt = date.fromisoformat(iso_date)
    if dt.month >= fy_start_month:
        start_year = dt.year
    else:
        start_year = dt.year - 1
    end_yy = (start_year + 1) % 100
    return f"{start_year}-{end_yy:02d}"


def build_voucher_field_data(voucher: VoucherRecord, *, date_format: str = "dd-MM-yyyy") -> dict[str, str]:
    """Centralized field mapping for Shared Voucher Paper (190 × 126 mm) CP/BP."""
    try:
        dt = date.fromisoformat(voucher.voucher_date)
        py_fmt = date_format.replace("yyyy", "%Y").replace("MM", "%m").replace("dd", "%d")
        formatted_date = dt.strftime(py_fmt)
    except ValueError:
        formatted_date = voucher.voucher_date

    ref = voucher.cheque_number or voucher.payment_reference or ""
    pay_mode_display = voucher.payment_mode.replace("_", " ").title()
    return {
        "voucher_heading": voucher.heading_text,
        "voucher_number": voucher.voucher_number,
        "date": formatted_date,
        "payee": voucher.payee_or_source,
        "payee_line_1": voucher.payee_or_source,
        "paid_to": voucher.payee_or_source,
        "donor_name": voucher.payee_or_source,
        "amount_digits": format_paise_indian(voucher.amount_paise, include_symbol=False),
        "amount_words": voucher.amount_words,
        "payment_mode": pay_mode_display,
        "cheque_number": ref,
        "expense_head": voucher.expense_head_name or "",
        "description": voucher.purpose or "",
        "purpose": voucher.purpose or "",
        "remarks": voucher.payment_reference or "",
    }


class VoucherService:
    """Service layer for Cash (CP) and Bank (BP) Payment Vouchers."""

    def __init__(self, db: DatabaseManager, audit: AuditService, financial_integration=None) -> None:
        self.db = db
        self.audit = audit
        self.financial_integration = financial_integration

    def create_voucher(
        self,
        actor: AuthenticatedUser,
        *,
        category: str,  # 'CP' | 'BP' | 'CONTRA' | 'BR' | 'OTHERS'
        voucher_date: str,
        payee_or_source: str,
        amount_paise: int,
        payment_mode: str = "cash",
        payment_reference: str = "",
        purpose: str = "",
        expense_head_id: int | None = None,
        cheque_id: int | None = None,
        fy_start_month: int = 4,
        contra_direction: str = "bank_to_cash",  # 'bank_to_cash' | 'cash_to_bank'
        br_subtype: str = "other",  # 'cancelled_cheque' | 'fd_principal' | 'fd_interest' | 'other'
        parent_voucher_id: int | None = None,
        accounting_classification: str | None = None,
    ) -> VoucherRecord:
        """Create a voucher (CP, BP, CONTRA, BR, OTHERS) with atomic FY sequence allocation."""
        actor.require_permission(PERM_DATA_WRITE)
        cat = (category or "").strip().upper()
        if cat not in ("CP", "BP", "CONTRA", "BR", "OTHERS"):
            raise VoucherError(f"Invalid voucher category '{category}'. Use CP, BP, CONTRA, BR, or OTHERS.")
        iso_date = parse_donation_date(voucher_date)
        clean_payee = (payee_or_source or "").strip()
        if not clean_payee:
            raise VoucherError("Payee / recipient name is required.")
        if not isinstance(amount_paise, int) or amount_paise <= 0:
            raise VoucherError("Voucher amount must be greater than zero.")

        if cat == "CP" and cheque_id is not None:
            raise VoucherError("Cash Payment Voucher (CP) cannot be linked to a cheque. Use BP or Contra instead.")
        if cat == "OTHERS" and not (accounting_classification or "").strip():
            raise VoucherError("OTHERS voucher requires an explicit accounting classification.")

        allowed_modes = ("cash", "cheque", "bank_transfer", "dd", "other")
        pm = (payment_mode or ("cash" if cat == "CP" else "cheque")).strip().lower()
        if pm not in allowed_modes:
            pm = "cash" if cat == "CP" else "bank_transfer"

        fy = compute_financial_year(iso_date, fy_start_month=fy_start_month)

        with self.db.session_scope() as session:
            # Validate optional cheque link (prevent duplicate or invalid linking).
            if cheque_id is not None:
                chq = session.execute(
                    text("SELECT cheque_number, lifecycle_status, payment_type FROM cheques WHERE id = :id;"),
                    {"id": cheque_id},
                ).fetchone()
                if chq is None:
                    raise VoucherError(f"Linked cheque #{cheque_id} not found.")
                if cat != "BR" and str(chq[1]) == "cancelled":
                    raise VoucherError("Cannot link a cancelled cheque to a payment/contra voucher.")
                if str(chq[2] or "").lower() == "self" and cat == "BP":
                    raise VoucherError("Self-cheque voucher must use Contra category instead of BP.")
                if cat != "BR":
                    already_linked = session.execute(
                        text(
                            "SELECT voucher_number FROM vouchers "
                            "WHERE cheque_id = :cid AND status = 'active' AND category != 'BR' LIMIT 1;"
                        ),
                        {"cid": cheque_id},
                    ).fetchone()
                    if already_linked is not None:
                        raise VoucherError(
                            f"Cheque #{chq[0]} is already linked to voucher '{already_linked[0]}'."
                        )

            # Atomic sequence allocation inside transaction.
            if cat == "BR" and parent_voucher_id is not None:
                p_row = session.execute(
                    text("SELECT sequence_number, voucher_number FROM vouchers WHERE id = :pid AND category = 'BR';"),
                    {"pid": parent_voucher_id},
                ).fetchone()
                if p_row is None:
                    raise VoucherError(f"Parent BR voucher #{parent_voucher_id} not found.")
                seq_num = int(p_row[0]) * 1000 + 1
                voucher_number = f"BR/{int(p_row[0]):02d}A-V"
            else:
                seq_row = session.execute(
                    text(
                        "SELECT next_sequence FROM voucher_sequences "
                        "WHERE financial_year = :fy AND category = :cat;"
                    ),
                    {"fy": fy, "cat": cat},
                ).fetchone()
                if seq_row is None:
                    seq_num = 1
                    session.execute(
                        text(
                            "INSERT INTO voucher_sequences (financial_year, category, next_sequence) "
                            "VALUES (:fy, :cat, 2);"
                        ),
                        {"fy": fy, "cat": cat},
                    )
                else:
                    seq_num = int(seq_row[0])
                    session.execute(
                        text(
                            "UPDATE voucher_sequences SET next_sequence = :next_seq "
                            "WHERE financial_year = :fy AND category = :cat;"
                        ),
                        {"next_seq": seq_num + 1, "fy": fy, "cat": cat},
                    )

                if cat == "CONTRA":
                    voucher_number = f"Contra/{seq_num:02d}"
                elif cat == "BR":
                    voucher_number = f"BR/{seq_num:02d}-V"
                elif cat == "OTHERS":
                    voucher_number = f"OTH/{seq_num:03d}"
                else:
                    voucher_number = f"{cat}/{seq_num:03d}"

            vtype = "contra" if cat == "CONTRA" else ("receipt" if cat == "BR" else "payment")
            res = session.execute(
                text(
                    "INSERT INTO vouchers "
                    "(financial_year, category, sequence_number, voucher_number, voucher_type, "
                    " voucher_date, payee_or_source, amount_paise, payment_mode, payment_reference, "
                    " purpose, expense_head_id, cheque_id, status, created_by, "
                    " accounting_classification, parent_voucher_id) "
                    "VALUES (:fy, :cat, :seq, :vno, :vtype, :vdate, :payee, :paise, :pm, "
                    "        :ref, :purpose, :eh_id, :chq_id, 'active', :uid, :aclass, :pvid);"
                ),
                {
                    "fy": fy,
                    "cat": cat,
                    "seq": seq_num,
                    "vno": voucher_number,
                    "vtype": vtype,
                    "vdate": iso_date,
                    "payee": clean_payee,
                    "paise": amount_paise,
                    "pm": pm,
                    "ref": (payment_reference or "").strip() or None,
                    "purpose": (purpose or "").strip() or None,
                    "eh_id": expense_head_id,
                    "chq_id": cheque_id,
                    "uid": actor.id,
                    "aclass": (accounting_classification or "").strip() or None,
                    "pvid": parent_voucher_id,
                },
            )
            voucher_id = int(res.lastrowid)  # type: ignore[arg-type]

            # Update cheque's optional voucher_ref without changing cheque issued/printed status.
            if cheque_id is not None and cat != "BR":
                session.execute(
                    text("UPDATE cheques SET voucher_ref = :vno WHERE id = :cid;"),
                    {"vno": voucher_number, "cid": cheque_id},
                )
            if self.financial_integration is not None:
                desc = (purpose or "").strip() or f"{cat} Voucher {voucher_number} - {clean_payee}"
                if cat == "CP":
                    self.financial_integration.post_cash_voucher(
                        actor,
                        voucher_id=voucher_id,
                        tx_date=iso_date,
                        amount_paise=amount_paise,
                        cheque_id=cheque_id,
                        description=desc,
                        session=session,
                    )
                elif cat == "CONTRA" and cheque_id is None:
                    # Cash deposit: cash -> bank; Withdrawal: bank -> cash
                    is_deposit = contra_direction == "cash_to_bank" or pm == "cash"
                    self.financial_integration.accounting.post_transaction(
                        actor,
                        tx_date=iso_date,
                        tx_type="contra",
                        account="both",
                        amount_paise=amount_paise,
                        cash_delta_paise=-amount_paise if is_deposit else amount_paise,
                        bank_delta_paise=amount_paise if is_deposit else -amount_paise,
                        description=desc,
                        source_type="voucher_contra",
                        source_id=voucher_id,
                        session=session,
                    )
                elif cat == "BR" and br_subtype != "cancelled_cheque":
                    # Cancelled cheque BR links to original reversal and never creates a second credit.
                    tx_t = "fd_transfer" if br_subtype == "fd_principal" else "income"
                    self.financial_integration.accounting.post_transaction(
                        actor,
                        tx_date=iso_date,
                        tx_type=tx_t,
                        account="bank",
                        amount_paise=amount_paise,
                        cash_delta_paise=0,
                        bank_delta_paise=amount_paise,
                        description=desc,
                        source_type="voucher_br",
                        source_id=voucher_id,
                        session=session,
                    )
                elif cat == "OTHERS" and (accounting_classification or "").strip().lower() in (
                    "income",
                    "expense",
                    "investment_recovery",
                ):
                    aclass = str(accounting_classification).strip().lower()
                    is_inflow = aclass in ("income", "investment_recovery")
                    delta = amount_paise if is_inflow else -amount_paise
                    self.financial_integration.accounting.post_transaction(
                        actor,
                        tx_date=iso_date,
                        tx_type=aclass,
                        account="cash" if pm == "cash" else "bank",
                        amount_paise=amount_paise,
                        cash_delta_paise=delta if pm == "cash" else 0,
                        bank_delta_paise=delta if pm != "cash" else 0,
                        description=desc,
                        source_type="voucher_others",
                        source_id=voucher_id,
                        session=session,
                    )

        self.audit.log_event(
            action="voucher_created",
            user_id=actor.id,
            entity_type="voucher",
            entity_id=voucher_id,
            details={
                "voucher_number": voucher_number,
                "category": cat,
                "payee": clean_payee,
                "amount_paise": amount_paise,
                "cheque_id": cheque_id,
            },
        )
        return self.get_voucher(actor, voucher_id)

    def update_voucher(
        self,
        actor: AuthenticatedUser,
        voucher_id: int,
        *,
        voucher_date: str,
        payee_or_source: str,
        amount_paise: int,
        payment_mode: str,
        payment_reference: str = "",
        purpose: str = "",
    ) -> VoucherRecord:
        actor.require_permission(PERM_DATA_WRITE)
        iso_date = parse_donation_date(voucher_date)
        clean_payee = (payee_or_source or "").strip()
        if not clean_payee:
            raise VoucherError("Payee / recipient name is required.")
        if amount_paise <= 0:
            raise VoucherError("Voucher amount must be greater than zero.")

        with self.db.session_scope() as session:
            existing = session.execute(
                text("SELECT status, voucher_number FROM vouchers WHERE id = :id;"),
                {"id": voucher_id},
            ).fetchone()
            if existing is None:
                raise VoucherError(f"Voucher #{voucher_id} not found.")
            if str(existing[0]) == "voided":
                raise VoucherError("Voided/cancelled vouchers cannot be edited.")
            vno = str(existing[1])
            session.execute(
                text(
                    "UPDATE vouchers SET voucher_date = :vdate, payee_or_source = :payee, "
                    "amount_paise = :paise, payment_mode = :pm, payment_reference = :ref, "
                    "purpose = :purpose WHERE id = :id;"
                ),
                {
                    "id": voucher_id,
                    "vdate": iso_date,
                    "payee": clean_payee,
                    "paise": amount_paise,
                    "pm": payment_mode,
                    "ref": (payment_reference or "").strip() or None,
                    "purpose": (purpose or "").strip() or None,
                },
            )
            if self.financial_integration is not None and payment_mode == "cash":
                self.financial_integration.repost_cash_voucher_on_edit(
                    actor,
                    voucher_id=voucher_id,
                    tx_date=iso_date,
                    amount_paise=amount_paise,
                    cheque_id=None,
                    description=(purpose or "").strip() or f"Cash Voucher {vno} - {clean_payee}",
                    session=session,
                )

        self.audit.log_event(
            action="voucher_updated",
            user_id=actor.id,
            entity_type="voucher",
            entity_id=voucher_id,
            details={"voucher_number": vno, "amount_paise": amount_paise},
        )
        return self.get_voucher(actor, voucher_id)

    def cancel_voucher(self, actor: AuthenticatedUser, voucher_id: int, *, reason: str) -> VoucherRecord:
        actor.require_permission(PERM_DATA_WRITE)
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise VoucherError("Cancellation reason is required.")
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT status, voucher_number, cheque_id FROM vouchers WHERE id = :id;"),
                {"id": voucher_id},
            ).fetchone()
            if row is None:
                raise VoucherError(f"Voucher #{voucher_id} not found.")
            if str(row[0]) == "voided":
                raise VoucherError("Voucher is already cancelled/voided.")
            vno = str(row[1])
            cid = int(row[2]) if row[2] is not None else None
            session.execute(
                text("UPDATE vouchers SET status = 'voided' WHERE id = :id;"),
                {"id": voucher_id},
            )
            if cid is not None:
                session.execute(
                    text("UPDATE cheques SET voucher_ref = NULL WHERE id = :cid AND voucher_ref = :vno;"),
                    {"cid": cid, "vno": vno},
                )
            if self.financial_integration is not None:
                self.financial_integration.cancel_cash_voucher(
                    actor,
                    voucher_id=voucher_id,
                    reason=clean_reason,
                    session=session,
                )

        self.audit.log_event(
            action="voucher_cancelled",
            user_id=actor.id,
            entity_type="voucher",
            entity_id=voucher_id,
            details={"voucher_number": vno, "reason": clean_reason},
        )
        return self.get_voucher(actor, voucher_id)

    def delete_voucher(
        self,
        actor: AuthenticatedUser,
        voucher_id: int,
        *,
        reason: str,
    ) -> dict[str, Any]:
        """Permanently delete an eligible unprinted, unlinked voucher (Administrator only).

        Blocks deletion and directs the user to Cancel Voucher instead if the voucher has:
        - print history (`print_jobs`), or
        - a linked cheque (`cheque_id IS NOT NULL`).

        Never modifies `voucher_sequences` or reuses voucher numbers.
        Preserves a complete audit snapshot after deletion.
        """
        actor.require_permission(PERM_VOUCHERS_DELETE)
        clean_reason = (reason or "").strip()
        if not clean_reason:
            raise VoucherError("A deletion reason is required.")

        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT id, voucher_number, category, voucher_date, payee_or_source, "
                    "       amount_paise, cheque_id, status "
                    "FROM vouchers WHERE id = :id;"
                ),
                {"id": voucher_id},
            ).fetchone()
            if row is None:
                raise VoucherError(f"Voucher #{voucher_id} not found.")

            vno = str(row[1])
            cat = str(row[2])
            vdate = str(row[3])
            payee = str(row[4])
            amount_paise = int(row[5])
            cheque_id = int(row[6]) if row[6] is not None else None
            status = str(row[7])

            print_jobs = int(
                session.execute(
                    text(
                        "SELECT COUNT(*) FROM print_jobs "
                        "WHERE document_type = 'payment_voucher' AND document_id = :id;"
                    ),
                    {"id": voucher_id},
                ).scalar_one()
            )
            if print_jobs > 0:
                raise VoucherError(
                    f"Cannot permanently delete voucher '{vno}' because it has print history. "
                    "Use 'Cancel Voucher' instead."
                )

            if cheque_id is not None:
                raise VoucherError(
                    f"Cannot permanently delete voucher '{vno}' because it is linked to a cheque. "
                    "Use 'Cancel Voucher' instead."
                )

            session.execute(text("DELETE FROM vouchers WHERE id = :id;"), {"id": voucher_id})

        details = {
            "voucher_id": voucher_id,
            "voucher_number": vno,
            "category": cat,
            "voucher_date": vdate,
            "payee_or_source": payee,
            "amount_paise": amount_paise,
            "previous_status": status,
            "reason": clean_reason,
            "deleted_by": actor.username,
        }
        self.audit.log_event(
            action="voucher_deleted",
            user_id=actor.id,
            entity_type="voucher",
            entity_id=voucher_id,
            details=details,
        )
        return details

    def get_voucher(self, actor: AuthenticatedUser, voucher_id: int) -> VoucherRecord:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            r = session.execute(
                text(
                    "SELECT v.id, v.financial_year, v.category, v.sequence_number, v.voucher_number, "
                    "       v.voucher_type, v.voucher_date, v.payee_or_source, v.amount_paise, "
                    "       v.payment_mode, COALESCE(v.payment_reference,''), COALESCE(v.purpose,''), "
                    "       v.expense_head_id, COALESCE(e.head_name,''), v.cheque_id, "
                    "       COALESCE(c.cheque_number,''), v.status, v.created_at "
                    "FROM vouchers v "
                    "LEFT JOIN expense_heads e ON e.id = v.expense_head_id "
                    "LEFT JOIN cheques c ON c.id = v.cheque_id "
                    "WHERE v.id = :id;"
                ),
                {"id": voucher_id},
            ).fetchone()
        if r is None:
            raise VoucherError(f"Voucher #{voucher_id} not found.")
        return self._row_to_record(r)

    def search_vouchers(
        self,
        actor: AuthenticatedUser,
        *,
        query: str = "",
        category: str | None = None,
        status: str | None = None,
        limit: int = 500,
    ) -> list[VoucherRecord]:
        actor.require_permission(PERM_DATA_READ)
        clauses: list[str] = ["v.category IN ('CP', 'BP')"]
        params: dict[str, Any] = {"limit": max(1, min(int(limit), 2000))}
        if query.strip():
            clauses.append(
                "(LOWER(v.voucher_number) LIKE :q OR LOWER(v.payee_or_source) LIKE :q "
                "OR LOWER(COALESCE(v.purpose,'')) LIKE :q OR LOWER(COALESCE(c.cheque_number,'')) LIKE :q)"
            )
            params["q"] = f"%{query.strip().lower()}%"
        if category in ("CP", "BP"):
            clauses.append("v.category = :cat")
            params["cat"] = category
        if status in ("active", "voided"):
            clauses.append("v.status = :st")
            params["st"] = status

        where_sql = f"WHERE {' AND '.join(clauses)}"
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT v.id, v.financial_year, v.category, v.sequence_number, v.voucher_number, "
                    "       v.voucher_type, v.voucher_date, v.payee_or_source, v.amount_paise, "
                    "       v.payment_mode, COALESCE(v.payment_reference,''), COALESCE(v.purpose,''), "
                    "       v.expense_head_id, COALESCE(e.head_name,''), v.cheque_id, "
                    "       COALESCE(c.cheque_number,''), v.status, v.created_at "
                    "FROM vouchers v "
                    "LEFT JOIN expense_heads e ON e.id = v.expense_head_id "
                    "LEFT JOIN cheques c ON c.id = v.cheque_id "
                    f"{where_sql} ORDER BY v.voucher_date DESC, v.id DESC LIMIT :limit;"
                ),
                params,
            ).fetchall()
        return [self._row_to_record(r) for r in rows]

    def get_dashboard_stats(self, actor: AuthenticatedUser) -> VoucherDashboardStats:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT category, status, COUNT(*), COALESCE(SUM(amount_paise), 0) "
                    "FROM vouchers WHERE category IN ('CP', 'BP') GROUP BY category, status;"
                )
            ).fetchall()
        total = cp_cnt = bp_cnt = cancelled = cp_amt = bp_amt = 0
        for cat, st, cnt, amt in rows:
            cnt_i, amt_i = int(cnt), int(amt)
            total += cnt_i
            if str(st) == "voided":
                cancelled += cnt_i
            elif str(cat) == "CP":
                cp_cnt += cnt_i
                cp_amt += amt_i
            elif str(cat) == "BP":
                bp_cnt += cnt_i
                bp_amt += amt_i
        return VoucherDashboardStats(
            total_count=total,
            cp_count=cp_cnt,
            bp_count=bp_cnt,
            cancelled_count=cancelled,
            cp_amount_paise=cp_amt,
            bp_amount_paise=bp_amt,
        )

    @staticmethod
    def _row_to_record(r) -> VoucherRecord:
        return VoucherRecord(
            id=int(r[0]),
            financial_year=str(r[1]),
            category=str(r[2]),
            sequence_number=int(r[3]),
            voucher_number=str(r[4]),
            voucher_type=str(r[5]),
            voucher_date=str(r[6]),
            payee_or_source=str(r[7]),
            amount_paise=int(r[8]),
            payment_mode=str(r[9]),
            payment_reference=str(r[10]),
            purpose=str(r[11]),
            expense_head_id=int(r[12]) if r[12] is not None else None,
            expense_head_name=str(r[13]),
            cheque_id=int(r[14]) if r[14] is not None else None,
            cheque_number=str(r[15]),
            status=str(r[16]),
            created_at=str(r[17]),
        )
