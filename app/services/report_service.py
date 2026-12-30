"""Phase 8 Reports, Analytics & Export service (Excel XLSX + UTF-8-BOM CSV).

Guarantees:
- Actual SQLite database records only (no mock data).
- Voided/cancelled records are excluded from active totals and shown in their own report.
- Prevents double-counting cheques linked to BP vouchers in bank-wise payment summaries.
- Exact integer-paise arithmetic converted to Decimal only at display/export time.
- RBAC enforced via `data.read`.
"""

from __future__ import annotations

import csv
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill
from openpyxl.utils import get_column_letter
from sqlalchemy import text

from app.core.permissions import PERM_DATA_READ, AuthenticatedUser
from app.domain.amount_words import format_paise_indian
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService

REPORT_TYPES: tuple[tuple[str, str], ...] = (
    ("donation_register", "Donation Register"),
    ("donor_statement", "Donor-wise Statement"),
    ("donation_summary", "Monthly / Yearly Donation Summary"),
    ("payment_mode_summary", "Payment Mode Summary"),
    ("cheque_register", "Cheque Register"),
    ("cheque_book_register", "Cheque Book Register"),
    ("cash_voucher_register", "Cash Voucher Register (CP)"),
    ("bank_voucher_register", "Bank Voucher Register (BP)"),
    ("bank_payment_summary", "Bank-wise Payment Summary"),
    ("cancelled_voided", "Cancelled and Voided Records Report"),
    ("fund_flow_statement", "Cash & Bank Fund Flow Statement"),
    ("donor_summary_matrix", "Donor Summary Matrix (Apr–Mar)"),
    ("cash_book", "Cash Book (Running Balance)"),
    ("bank_book", "Bank Book (Running Balance)"),
    ("student_assistance_history", "Student-wise Educational Assistance History"),
    ("educational_assistance_summary", "Educational Assistance Category Summary"),
    ("grouped_cheque_register", "Grouped Cheque Issue Register"),
    ("contra_report", "Contra Transaction Report"),
)
REPORT_TYPE_LABELS: dict[str, str] = dict(REPORT_TYPES)


@dataclass(frozen=True)
class ReportFilters:
    date_from: str | None = None
    date_to: str | None = None
    financial_year: str | None = None
    payment_mode: str | None = None
    donation_purpose: str | None = None
    cheque_category: str | None = None
    voucher_type: str | None = None
    bank_name: str | None = None
    status: str | None = None
    donor_query: str | None = None


@dataclass(frozen=True)
class ReportResult:
    report_key: str
    title: str
    columns: list[str]
    rows: list[list[Any]]
    total_amount_paise: int | None = None
    record_count: int = 0
    notes: str = ""
    amount_column_indices: tuple[int, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class AnalyticsSnapshot:
    total_donations_count: int
    total_donations_paise: int
    voided_donations_count: int
    total_cheques_count: int
    cancelled_cheques_count: int
    cheques_total_paise: int
    total_cp_count: int
    total_cp_paise: int
    total_bp_count: int
    total_bp_paise: int
    cancelled_vouchers_count: int
    total_books_count: int
    remaining_leaves_total: int
    unique_bank_payments_paise: int  # Deduplicated: BP vouchers + unlinked non-cancelled cheques


def _paise_to_rupees_float(paise: int) -> float:
    return float((Decimal(int(paise)) / Decimal(100)).quantize(Decimal("0.01")))


def _fy_date_range(fy: str | None) -> tuple[str | None, str | None]:
    if not fy or "-" not in fy:
        return None, None
    try:
        start_year = int(fy.split("-")[0])
        return f"{start_year}-04-01", f"{start_year + 1}-03-31"
    except ValueError:
        return None, None


class ReportService:
    """Generates live reports, dashboard analytics, and XLSX / UTF-8-BOM CSV exports."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    def get_analytics(self, actor: AuthenticatedUser) -> AnalyticsSnapshot:
        actor.require_permission(PERM_DATA_READ)
        with self.db.session_scope() as session:
            d_active = session.execute(
                text("SELECT COUNT(*), COALESCE(SUM(amount_paise),0) FROM donations WHERE status = 'active';")
            ).fetchone()
            d_void = int(
                session.execute(text("SELECT COUNT(*) FROM donations WHERE status = 'voided';")).scalar_one()
            )

            c_active = session.execute(
                text(
                    "SELECT COUNT(*), COALESCE(SUM(amount_paise),0) FROM cheques "
                    "WHERE COALESCE(lifecycle_status,'draft') != 'cancelled';"
                )
            ).fetchone()
            c_cancel = int(
                session.execute(
                    text("SELECT COUNT(*) FROM cheques WHERE COALESCE(lifecycle_status,'draft') = 'cancelled';")
                ).scalar_one()
            )

            cp_row = session.execute(
                text("SELECT COUNT(*), COALESCE(SUM(amount_paise),0) FROM vouchers WHERE category = 'CP' AND status = 'active';")
            ).fetchone()
            bp_row = session.execute(
                text("SELECT COUNT(*), COALESCE(SUM(amount_paise),0) FROM vouchers WHERE category = 'BP' AND status = 'active';")
            ).fetchone()
            v_cancel = int(
                session.execute(
                    text("SELECT COUNT(*) FROM vouchers WHERE category IN ('CP','BP') AND status = 'voided';")
                ).scalar_one()
            )

            # Deduplicated bank payments: all active BP vouchers + active cheques NOT linked to any active BP voucher.
            unlinked_chq_paise = int(
                session.execute(
                    text(
                        "SELECT COALESCE(SUM(c.amount_paise), 0) FROM cheques c "
                        "WHERE COALESCE(c.lifecycle_status,'draft') != 'cancelled' "
                        "AND NOT EXISTS ("
                        "  SELECT 1 FROM vouchers v WHERE v.cheque_id = c.id AND v.status = 'active'"
                        ");"
                    )
                ).scalar_one()
            )

            books = session.execute(
                text("SELECT id, starting_number, ending_number FROM cheque_books;")
            ).fetchall()
            remaining_total = 0
            for bid, s_no, e_no in books:
                if str(s_no).isdigit() and str(e_no).isdigit():
                    cap = int(str(e_no)) - int(str(s_no)) + 1
                    used = int(
                        session.execute(
                            text("SELECT COUNT(*) FROM cheques WHERE cheque_book_id = :bid;"),
                            {"bid": int(bid)},
                        ).scalar_one()
                    )
                    remaining_total += max(0, cap - used)

        bp_paise = int(bp_row[1]) if bp_row else 0
        return AnalyticsSnapshot(
            total_donations_count=int(d_active[0]) if d_active else 0,
            total_donations_paise=int(d_active[1]) if d_active else 0,
            voided_donations_count=d_void,
            total_cheques_count=int(c_active[0]) if c_active else 0,
            cancelled_cheques_count=c_cancel,
            cheques_total_paise=int(c_active[1]) if c_active else 0,
            total_cp_count=int(cp_row[0]) if cp_row else 0,
            total_cp_paise=int(cp_row[1]) if cp_row else 0,
            total_bp_count=int(bp_row[0]) if bp_row else 0,
            total_bp_paise=bp_paise,
            cancelled_vouchers_count=v_cancel,
            total_books_count=len(books),
            remaining_leaves_total=remaining_total,
            unique_bank_payments_paise=bp_paise + unlinked_chq_paise,
        )

    def run_report(
        self,
        actor: AuthenticatedUser,
        report_key: str,
        filters: ReportFilters | None = None,
    ) -> ReportResult:
        actor.require_permission(PERM_DATA_READ)
        f = filters or ReportFilters()
        dfrom, dto = f.date_from, f.date_to
        if f.financial_year and (not dfrom and not dto):
            dfrom, dto = _fy_date_range(f.financial_year)

        if report_key == "donation_register":
            return self._donation_register(f, dfrom, dto)
        if report_key == "donor_statement":
            return self._donor_statement(f, dfrom, dto)
        if report_key == "donation_summary":
            return self._donation_summary(f, dfrom, dto)
        if report_key == "payment_mode_summary":
            return self._payment_mode_summary(f, dfrom, dto)
        if report_key == "cheque_register":
            return self._cheque_register(f, dfrom, dto)
        if report_key == "cheque_book_register":
            return self._cheque_book_register()
        if report_key == "cash_voucher_register":
            return self._voucher_register("CP", f, dfrom, dto)
        if report_key == "bank_voucher_register":
            return self._voucher_register("BP", f, dfrom, dto)
        if report_key == "bank_payment_summary":
            return self._bank_payment_summary(f, dfrom, dto)
        if report_key == "cancelled_voided":
            return self._cancelled_voided(dfrom, dto)
        if report_key == "fund_flow_statement":
            return self._fund_flow_statement(f, dfrom, dto)
        if report_key == "donor_summary_matrix":
            return self._donor_summary_matrix(f, dfrom, dto)
        if report_key == "cash_book":
            return self._ledger_book("cash", dfrom, dto)
        if report_key == "bank_book":
            return self._ledger_book("bank", dfrom, dto)
        if report_key == "student_assistance_history":
            return self._student_assistance_history(f, dfrom, dto)
        if report_key == "educational_assistance_summary":
            return self._educational_assistance_summary(dfrom, dto)
        if report_key == "grouped_cheque_register":
            return self._grouped_cheque_register(dfrom, dto)
        if report_key == "contra_report":
            return self._contra_report(dfrom, dto)
        raise ValueError(f"Unknown report key: {report_key!r}")

    def _donation_register(self, f: ReportFilters, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["d.status = 'active'"]
        params: dict[str, Any] = {}
        if dfrom:
            clauses.append("d.donation_date >= :dfrom")
            params["dfrom"] = dfrom
        if dto:
            clauses.append("d.donation_date <= :dto")
            params["dto"] = dto
        if f.payment_mode:
            clauses.append("COALESCE(d.payment_method, d.payment_mode) = :pm")
            params["pm"] = f.payment_mode
        if f.donation_purpose:
            clauses.append("LOWER(d.purpose) LIKE :pur")
            params["pur"] = f"%{f.donation_purpose.lower()}%"
        if f.donor_query:
            clauses.append("LOWER(dn.donor_name) LIKE :dq")
            params["dq"] = f"%{f.donor_query.lower()}%"
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT d.donation_date, dn.donor_name, d.amount_paise, "
                    "       COALESCE(d.payment_method, d.payment_mode), "
                    "       COALESCE(d.cheque_number, d.payment_reference, ''), d.purpose, "
                    "       COALESCE(d.receipt_print_status, 'pending') "
                    "FROM donations d JOIN donors dn ON dn.id = d.donor_id "
                    f"WHERE {' AND '.join(clauses)} ORDER BY d.donation_date ASC, d.id ASC;"
                ),
                params,
            ).fetchall()
        out = [
            [str(r[0]), str(r[1]), _paise_to_rupees_float(int(r[2])), str(r[3]).upper(), str(r[4]), str(r[5]), str(r[6]).title()]
            for r in rows
        ]
        total = sum(int(r[2]) for r in rows)
        return ReportResult(
            report_key="donation_register",
            title=REPORT_TYPE_LABELS["donation_register"],
            columns=["Date", "Donor Name", "Amount (₹)", "Payment Mode", "Ref / Cheque No", "Purpose", "Receipt Status"],
            rows=out,
            total_amount_paise=total,
            record_count=len(out),
            amount_column_indices=(2,),
        )

    def _donor_statement(self, f: ReportFilters, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["d.status = 'active'"]
        params: dict[str, Any] = {}
        if dfrom:
            clauses.append("d.donation_date >= :dfrom")
            params["dfrom"] = dfrom
        if dto:
            clauses.append("d.donation_date <= :dto")
            params["dto"] = dto
        if f.donor_query:
            clauses.append("LOWER(dn.donor_name) LIKE :dq")
            params["dq"] = f"%{f.donor_query.lower()}%"
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT dn.donor_name, COUNT(*), COALESCE(SUM(d.amount_paise),0) "
                    "FROM donations d JOIN donors dn ON dn.id = d.donor_id "
                    f"WHERE {' AND '.join(clauses)} GROUP BY dn.donor_name ORDER BY dn.donor_name ASC;"
                ),
                params,
            ).fetchall()
        out = [[str(r[0]), int(r[1]), _paise_to_rupees_float(int(r[2]))] for r in rows]
        total = sum(int(r[2]) for r in rows)
        return ReportResult(
            report_key="donor_statement",
            title=REPORT_TYPE_LABELS["donor_statement"],
            columns=["Donor Name", "Donations Count", "Total Amount (₹)"],
            rows=out,
            total_amount_paise=total,
            record_count=len(out),
            amount_column_indices=(2,),
        )

    def _donation_summary(self, f: ReportFilters, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["status = 'active'"]
        params: dict[str, Any] = {}
        if dfrom:
            clauses.append("donation_date >= :dfrom")
            params["dfrom"] = dfrom
        if dto:
            clauses.append("donation_date <= :dto")
            params["dto"] = dto
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT SUBSTR(donation_date, 1, 7) AS ym, COUNT(*), COALESCE(SUM(amount_paise),0) "
                    f"FROM donations WHERE {' AND '.join(clauses)} GROUP BY ym ORDER BY ym ASC;"
                ),
                params,
            ).fetchall()
        out = [[str(r[0]), int(r[1]), _paise_to_rupees_float(int(r[2]))] for r in rows]
        total = sum(int(r[2]) for r in rows)
        return ReportResult(
            report_key="donation_summary",
            title=REPORT_TYPE_LABELS["donation_summary"],
            columns=["Month (YYYY-MM)", "Count", "Total Amount (₹)"],
            rows=out,
            total_amount_paise=total,
            record_count=len(out),
            amount_column_indices=(2,),
        )

    def _payment_mode_summary(self, f: ReportFilters, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["status = 'active'"]
        params: dict[str, Any] = {}
        if dfrom:
            clauses.append("donation_date >= :dfrom")
            params["dfrom"] = dfrom
        if dto:
            clauses.append("donation_date <= :dto")
            params["dto"] = dto
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT COALESCE(payment_method, payment_mode) AS pm, COUNT(*), COALESCE(SUM(amount_paise),0) "
                    f"FROM donations WHERE {' AND '.join(clauses)} GROUP BY pm ORDER BY pm ASC;"
                ),
                params,
            ).fetchall()
        out = [[str(r[0]).replace("_", " ").title(), int(r[1]), _paise_to_rupees_float(int(r[2]))] for r in rows]
        total = sum(int(r[2]) for r in rows)
        return ReportResult(
            report_key="payment_mode_summary",
            title=REPORT_TYPE_LABELS["payment_mode_summary"],
            columns=["Payment Mode", "Count", "Total Amount (₹)"],
            rows=out,
            total_amount_paise=total,
            record_count=len(out),
            amount_column_indices=(2,),
        )

    def _cheque_register(self, f: ReportFilters, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["COALESCE(lifecycle_status,'draft') != 'cancelled'"]
        params: dict[str, Any] = {}
        if dfrom:
            clauses.append("cheque_date >= :dfrom")
            params["dfrom"] = dfrom
        if dto:
            clauses.append("cheque_date <= :dto")
            params["dto"] = dto
        if f.cheque_category:
            clauses.append("COALESCE(cheque_category, payment_type) = :cat")
            params["cat"] = f.cheque_category
        if f.bank_name:
            clauses.append("LOWER(COALESCE(bank_name,'')) LIKE :bn")
            params["bn"] = f"%{f.bank_name.lower()}%"
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT cheque_number, cheque_date, payee_name, amount_paise, "
                    "       COALESCE(cheque_category, payment_type), COALESCE(bank_name,''), "
                    "       COALESCE(voucher_ref,''), COALESCE(lifecycle_status,'draft') "
                    f"FROM cheques WHERE {' AND '.join(clauses)} ORDER BY cheque_date ASC, id ASC;"
                ),
                params,
            ).fetchall()
        out = [
            [str(r[0]), str(r[1]), str(r[2]), _paise_to_rupees_float(int(r[3])), str(r[4]).title(), str(r[5]), str(r[6]), str(r[7]).title()]
            for r in rows
        ]
        total = sum(int(r[3]) for r in rows)
        return ReportResult(
            report_key="cheque_register",
            title=REPORT_TYPE_LABELS["cheque_register"],
            columns=["Cheque No", "Date", "Payee", "Amount (₹)", "Category", "Bank", "Linked Voucher", "Status"],
            rows=out,
            total_amount_paise=total,
            record_count=len(out),
            amount_column_indices=(3,),
        )

    def _cheque_book_register(self) -> ReportResult:
        with self.db.session_scope() as session:
            books = session.execute(
                text(
                    "SELECT id, COALESCE(bank_name,''), COALESCE(account_label,''), "
                    "       starting_number, ending_number, COALESCE(next_number,''), COALESCE(status,'active') "
                    "FROM cheque_books ORDER BY id ASC;"
                )
            ).fetchall()
            out: list[list[Any]] = []
            for bid, bank, acct, s_no, e_no, n_no, st in books:
                cap = (int(str(e_no)) - int(str(s_no)) + 1) if str(s_no).isdigit() and str(e_no).isdigit() else 0
                used = int(
                    session.execute(
                        text("SELECT COUNT(DISTINCT cheque_number) FROM cheques WHERE cheque_book_id = :bid AND status = 'issued' AND COALESCE(lifecycle_status,'draft') != 'cancelled';"),
                        {"bid": int(bid)},
                    ).scalar_one()
                )
                canc = int(
                    session.execute(
                        text("SELECT COUNT(DISTINCT cheque_number) FROM cheques WHERE cheque_book_id = :bid AND COALESCE(lifecycle_status,'draft') = 'cancelled';"),
                        {"bid": int(bid)},
                    ).scalar_one()
                )
                rem = max(0, cap - used - canc)
                out.append([str(bank), str(acct), str(s_no), str(e_no), str(n_no), used, canc, rem, str(st).title()])
        return ReportResult(
            report_key="cheque_book_register",
            title=REPORT_TYPE_LABELS["cheque_book_register"],
            columns=["Bank", "Account", "Start", "End", "Next No", "Used", "Cancelled", "Remaining", "Status"],
            rows=out,
            total_amount_paise=None,
            record_count=len(out),
        )

    def _voucher_register(self, cat: str, f: ReportFilters, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["v.category = :cat", "v.status = 'active'"]
        params: dict[str, Any] = {"cat": cat}
        if dfrom:
            clauses.append("v.voucher_date >= :dfrom")
            params["dfrom"] = dfrom
        if dto:
            clauses.append("v.voucher_date <= :dto")
            params["dto"] = dto
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT v.voucher_number, v.voucher_date, v.payee_or_source, v.amount_paise, "
                    "       v.payment_mode, COALESCE(c.cheque_number, v.payment_reference, ''), COALESCE(v.purpose,'') "
                    "FROM vouchers v LEFT JOIN cheques c ON c.id = v.cheque_id "
                    f"WHERE {' AND '.join(clauses)} ORDER BY v.voucher_date ASC, v.id ASC;"
                ),
                params,
            ).fetchall()
        out = [
            [str(r[0]), str(r[1]), str(r[2]), _paise_to_rupees_float(int(r[3])), str(r[4]).title(), str(r[5]), str(r[6])]
            for r in rows
        ]
        total = sum(int(r[3]) for r in rows)
        key = "cash_voucher_register" if cat == "CP" else "bank_voucher_register"
        return ReportResult(
            report_key=key,
            title=REPORT_TYPE_LABELS[key],
            columns=["Voucher No", "Date", "Payee", "Amount (₹)", "Mode", "Cheque / Ref", "Purpose"],
            rows=out,
            total_amount_paise=total,
            record_count=len(out),
            amount_column_indices=(3,),
        )

    def _bank_payment_summary(self, f: ReportFilters, dfrom: str | None, dto: str | None) -> ReportResult:
        """Deduplicated bank payment summary (BP vouchers + unlinked active cheques)."""
        v_clauses = ["v.category = 'BP'", "v.status = 'active'"]
        c_clauses = [
            "COALESCE(c.lifecycle_status,'draft') != 'cancelled'",
            "NOT EXISTS (SELECT 1 FROM vouchers v WHERE v.cheque_id = c.id AND v.status = 'active')",
        ]
        params: dict[str, Any] = {}
        if dfrom:
            v_clauses.append("v.voucher_date >= :dfrom")
            c_clauses.append("c.cheque_date >= :dfrom")
            params["dfrom"] = dfrom
        if dto:
            v_clauses.append("v.voucher_date <= :dto")
            c_clauses.append("c.cheque_date <= :dto")
            params["dto"] = dto
        with self.db.session_scope() as session:
            v_rows = session.execute(
                text(
                    "SELECT COALESCE(c.bank_name, 'Unspecified Bank'), COUNT(*), COALESCE(SUM(v.amount_paise),0) "
                    "FROM vouchers v LEFT JOIN cheques c ON c.id = v.cheque_id "
                    f"WHERE {' AND '.join(v_clauses)} GROUP BY COALESCE(c.bank_name, 'Unspecified Bank');"
                ),
                params,
            ).fetchall()
            c_rows = session.execute(
                text(
                    "SELECT COALESCE(c.bank_name, 'Unspecified Bank'), COUNT(*), COALESCE(SUM(c.amount_paise),0) "
                    "FROM cheques c "
                    f"WHERE {' AND '.join(c_clauses)} GROUP BY COALESCE(c.bank_name, 'Unspecified Bank');"
                ),
                params,
            ).fetchall()
        totals: dict[str, list[int]] = {}
        for bank, cnt, amt in v_rows:
            totals.setdefault(str(bank), [0, 0])
            totals[str(bank)][0] += int(cnt)
            totals[str(bank)][1] += int(amt)
        for bank, cnt, amt in c_rows:
            totals.setdefault(str(bank), [0, 0])
            totals[str(bank)][0] += int(cnt)
            totals[str(bank)][1] += int(amt)
        out = [[bank, v[0], _paise_to_rupees_float(v[1])] for bank, v in sorted(totals.items())]
        grand = sum(v[1] for v in totals.values())
        return ReportResult(
            report_key="bank_payment_summary",
            title=REPORT_TYPE_LABELS["bank_payment_summary"],
            columns=["Bank", "Payment Count (Deduplicated)", "Total Amount (₹)"],
            rows=out,
            total_amount_paise=grand,
            record_count=len(out),
            notes="Deduplicated: cheques linked to active BP vouchers are counted once.",
            amount_column_indices=(2,),
        )

    def _cancelled_voided(self, dfrom: str | None, dto: str | None) -> ReportResult:
        out: list[list[Any]] = []
        with self.db.session_scope() as session:
            for r in session.execute(
                text(
                    "SELECT d.donation_date, dn.donor_name, d.amount_paise, COALESCE(d.void_reason,'') "
                    "FROM donations d JOIN donors dn ON dn.id = d.donor_id WHERE d.status = 'voided';"
                )
            ).fetchall():
                if (not dfrom or str(r[0]) >= dfrom) and (not dto or str(r[0]) <= dto):
                    out.append(["Donation", str(r[0]), str(r[1]), _paise_to_rupees_float(int(r[2])), str(r[3])])
            for r in session.execute(
                text(
                    "SELECT cheque_date, cheque_number || ' — ' || payee_name, amount_paise, COALESCE(cancel_reason,'') "
                    "FROM cheques WHERE COALESCE(lifecycle_status,'draft') = 'cancelled';"
                )
            ).fetchall():
                if (not dfrom or str(r[0]) >= dfrom) and (not dto or str(r[0]) <= dto):
                    out.append(["Cheque", str(r[0]), str(r[1]), _paise_to_rupees_float(int(r[2])), str(r[3])])
            for r in session.execute(
                text(
                    "SELECT voucher_date, voucher_number || ' — ' || payee_or_source, amount_paise, '' "
                    "FROM vouchers WHERE status = 'voided';"
                )
            ).fetchall():
                if (not dfrom or str(r[0]) >= dfrom) and (not dto or str(r[0]) <= dto):
                    out.append(["Voucher", str(r[0]), str(r[1]), _paise_to_rupees_float(int(r[2])), str(r[3])])
        return ReportResult(
            report_key="cancelled_voided",
            title=REPORT_TYPE_LABELS["cancelled_voided"],
            columns=["Record Type", "Date", "Name / Reference", "Amount (₹)", "Reason"],
            rows=out,
            total_amount_paise=None,
            record_count=len(out),
            amount_column_indices=(3,),
        )

    def _fund_flow_statement(
        self, f: ReportFilters, dfrom: str | None, dto: str | None
    ) -> ReportResult:
        from datetime import date
        from app.services.accounting_service import accounting_week_bounds, fy_date_bounds, fy_label_for_date

        end_d = date.fromisoformat(dto) if dto else date.today()
        fy = f.financial_year or fy_label_for_date(end_d)
        fy_start, _fy_end = fy_date_bounds(fy)
        if dfrom:
            wk_start = date.fromisoformat(dfrom)
        else:
            wk_start, _wk_end = accounting_week_bounds(end_d)
        is_week = (end_d - wk_start).days <= 7
        period_lbl = "This Week" if is_week else "This Period"

        with self.db.session_scope() as session:
            fy_row = session.execute(
                text(
                    "SELECT COALESCE(opening_cash_paise, 0), COALESCE(opening_bank_paise, 0) "
                    "FROM financial_years WHERE fy_label = :fy;"
                ),
                {"fy": fy},
            ).fetchone()
            fy_open_cash = int(fy_row[0]) if fy_row else 0
            fy_open_bank = int(fy_row[1]) if fy_row else 0

            prior_wk = session.execute(
                text(
                    "SELECT COALESCE(SUM(cash_delta_paise), 0), COALESCE(SUM(bank_delta_paise), 0) "
                    "FROM accounting_transactions "
                    "WHERE is_reversed = 0 AND tx_type != 'reversal' "
                    "  AND tx_date >= :fy_s AND tx_date < :wk_s;"
                ),
                {"fy_s": fy_start.isoformat(), "wk_s": wk_start.isoformat()},
            ).fetchone()
            wk_open_cash = fy_open_cash + (int(prior_wk[0]) if prior_wk else 0)
            wk_open_bank = fy_open_bank + (int(prior_wk[1]) if prior_wk else 0)

            tx_rows = session.execute(
                text(
                    "SELECT tx_date, tx_type, cash_delta_paise, bank_delta_paise, "
                    "       COALESCE(source_type, ''), description "
                    "FROM accounting_transactions "
                    "WHERE is_reversed = 0 AND tx_type != 'reversal' "
                    "  AND tx_date >= :fy_s AND tx_date <= :end_d;"
                ),
                {"fy_s": fy_start.isoformat(), "end_d": end_d.isoformat()},
            ).fetchall()

        buckets = [
            "Miscellaneous Income",
            "Cash Withdrawal / Deposit",
            "Donations",
            "FD Proceeds",
            "Interest Income",
            "Educational Assistance",
            "Educational Books & Stationery",
            "Educational Reimbursement",
            "FD Investment",
            "Expenses",
        ]
        wk_c = {b: 0 for b in buckets}
        yr_c = {b: 0 for b in buckets}
        wk_b = {b: 0 for b in buckets}
        yr_b = {b: 0 for b in buckets}

        for r in tx_rows:
            dt_s, ttype, cd, bd, stype, desc = str(r[0]), str(r[1]), int(r[2]), int(r[3]), str(r[4]), str(r[5]).lower()
            in_wk = dt_s >= wk_start.isoformat()
            if ttype == "contra":
                b = "Cash Withdrawal / Deposit"
            elif ttype == "fd_transfer":
                b = "FD Proceeds" if (cd + bd) > 0 else "FD Investment"
            elif ttype == "income":
                if stype == "donation" or stype.startswith("donation_rev_"):
                    b = "Donations"
                elif "interest" in desc:
                    b = "Interest Income"
                else:
                    b = "Miscellaneous Income"
            else:
                if "book" in desc:
                    b = "Educational Books & Stationery"
                elif "reimburse" in desc:
                    b = "Educational Reimbursement"
                elif stype == "cheque_issue" or "scholar" in desc or "assist" in desc:
                    b = "Educational Assistance"
                else:
                    b = "Expenses"

            yr_c[b] += cd
            yr_b[b] += bd
            if in_wk:
                wk_c[b] += cd
                wk_b[b] += bd

        inflow_keys = ["Miscellaneous Income", "Cash Withdrawal / Deposit", "Donations", "FD Proceeds", "Interest Income"]
        outflow_keys = ["Educational Assistance", "Educational Books & Stationery", "Educational Reimbursement", "FD Investment", "Expenses"]

        def _fmt_pair(c_wk: int, c_yr: int, label: str, b_wk: int, b_yr: int) -> list[object]:
            return [
                format_paise_indian(c_wk),
                format_paise_indian(c_yr),
                label,
                format_paise_indian(b_wk),
                format_paise_indian(b_yr),
            ]

        sub_in_wk_c = sum(max(0, wk_c[k]) for k in inflow_keys)
        sub_in_yr_c = sum(max(0, yr_c[k]) for k in inflow_keys)
        sub_in_wk_b = sum(max(0, wk_b[k]) for k in inflow_keys)
        sub_in_yr_b = sum(max(0, yr_b[k]) for k in inflow_keys)

        sub_out_wk_c = sum(abs(min(0, wk_c[k])) if k == "Cash Withdrawal / Deposit" else abs(wk_c[k]) for k in outflow_keys)
        sub_out_yr_c = sum(abs(min(0, yr_c[k])) if k == "Cash Withdrawal / Deposit" else abs(yr_c[k]) for k in outflow_keys)
        sub_out_wk_b = sum(abs(min(0, wk_b[k])) if k == "Cash Withdrawal / Deposit" else abs(wk_b[k]) for k in outflow_keys)
        sub_out_yr_b = sum(abs(min(0, yr_b[k])) if k == "Cash Withdrawal / Deposit" else abs(yr_b[k]) for k in outflow_keys)

        wk_close_c = wk_open_cash + sum(wk_c.values())
        yr_close_c = fy_open_cash + sum(yr_c.values())
        wk_close_b = wk_open_bank + sum(wk_b.values())
        yr_close_b = fy_open_bank + sum(yr_b.values())

        rows: list[list[object]] = [_fmt_pair(wk_open_cash, fy_open_cash, "Opening Balance", wk_open_bank, fy_open_bank)]
        for k in inflow_keys:
            rows.append(_fmt_pair(wk_c[k], yr_c[k], k, wk_b[k], yr_b[k]))
        rows.append(_fmt_pair(sub_in_wk_c, sub_in_yr_c, "Subtotal Inflows", sub_in_wk_b, sub_in_yr_b))
        for k in outflow_keys:
            rows.append(_fmt_pair(abs(wk_c[k]), abs(yr_c[k]), k, abs(wk_b[k]), abs(yr_b[k])))
        rows.append(_fmt_pair(sub_out_wk_c, sub_out_yr_c, "Subtotal Outflows", sub_out_wk_b, sub_out_yr_b))
        rows.append(_fmt_pair(wk_close_c, yr_close_c, "Closing Balance", wk_close_b, yr_close_b))

        with self.db.session_scope() as session:
            chq_list = session.execute(
                text(
                    "SELECT cheque_category, cheque_number, payee_name, COALESCE(remarks, ''), amount_paise "
                    "FROM cheques "
                    "WHERE lifecycle_status != 'cancelled' AND cheque_date >= :wk_s AND cheque_date <= :end_d "
                    "ORDER BY cheque_category ASC, cheque_date ASC;"
                ),
                {"wk_s": wk_start.isoformat(), "end_d": end_d.isoformat()},
            ).fetchall()

        cat_counts: dict[str, tuple[int, int]] = {}
        for c in chq_list:
            cat = str(c[0])
            cnt, amt = cat_counts.get(cat, (0, 0))
            cat_counts[cat] = (cnt + 1, amt + int(c[4]))

        assist_cnt, assist_amt = cat_counts.get("scholarship", (0, 0))
        books_cnt, books_amt = cat_counts.get("books", (0, 0))
        reimb_cnt, reimb_amt = cat_counts.get("reimbursement", (0, 0))
        tot_assist_cnt = assist_cnt + books_cnt + reimb_cnt
        tot_assist_amt = assist_amt + books_amt + reimb_amt
        tot_don_yr = yr_c["Donations"] + yr_b["Donations"]

        rows.append(["", "", "--- Summary Metrics ---", "", ""])
        rows.append([str(assist_cnt), "", "Educational Assistance Tx Count", "", ""])
        rows.append([str(books_cnt), "", "Books Tx Count", "", ""])
        rows.append([str(reimb_cnt), "", "Reimbursement Tx Count", "", ""])
        rows.append([str(tot_assist_cnt), format_paise_indian(tot_assist_amt), "Total Educational Assistance", "", ""])
        rows.append(["", format_paise_indian(tot_don_yr), "Total Donations (Cash + Bank)", "", ""])
        rows.append(["", "", "--- Cheques Issued (Grouped) ---", "", ""])
        for idx, c in enumerate(chq_list, start=1):
            desc = f"[{c[0]}] {c[2]}" + (f" - {c[3]}" if c[3] else "")
            rows.append([str(idx), str(c[1]), desc, format_paise_indian(int(c[4])), ""])

        return ReportResult(
            report_key="fund_flow_statement",
            title=f"Cash & Bank Fund Flow Statement ({wk_start.isoformat()} to {end_d.isoformat()})",
            columns=["Cash This Week", "Cash This Year", "Description", "Bank This Week", "Bank This Year"],
            rows=rows,
            total_amount_paise=yr_close_c + yr_close_b,
            record_count=len(rows),
        )

    def _donor_summary_matrix(
        self, f: ReportFilters, dfrom: str | None, dto: str | None
    ) -> ReportResult:
        from app.services.accounting_service import fy_date_bounds

        fy = f.financial_year or "2026-27"
        sd, ed = fy_date_bounds(fy)
        s_str = dfrom or sd.isoformat()
        e_str = dto or ed.isoformat()
        clauses = ["dn.status = 'active'", "dn.donation_date >= :sd", "dn.donation_date <= :ed"]
        params: dict[str, object] = {"sd": s_str, "ed": e_str}
        if f.donor_query and f.donor_query.strip():
            clauses.append("LOWER(d.donor_name) LIKE :dname")
            params["dname"] = f"%{f.donor_query.strip().lower()}%"
        where = "WHERE " + " AND ".join(clauses)
        with self.db.session_scope() as session:
            raw = session.execute(
                text(
                    "SELECT d.donor_name, substr(dn.donation_date, 6, 2), SUM(dn.amount_paise) "
                    "FROM donations dn JOIN donors d ON d.id = dn.donor_id "
                    f"{where} GROUP BY d.donor_name, substr(dn.donation_date, 6, 2) "
                    "ORDER BY d.donor_name ASC;"
                ),
                params,
            ).fetchall()
        months = ["04", "05", "06", "07", "08", "09", "10", "11", "12", "01", "02", "03"]
        by_donor: dict[str, dict[str, int]] = {}
        for r in raw:
            by_donor.setdefault(str(r[0]), {})[str(r[1])] = int(r[2])
        rows: list[list[object]] = []
        month_totals = {m: 0 for m in months}
        for idx, (dname, mdict) in enumerate(sorted(by_donor.items()), start=1):
            tot = sum(mdict.get(m, 0) for m in months)
            for m in months:
                month_totals[m] += mdict.get(m, 0)
            rows.append(
                [str(idx), dname]
                + [format_paise_indian(mdict.get(m, 0)) if mdict.get(m, 0) else "-" for m in months]
                + [format_paise_indian(tot)]
            )
        grand = sum(month_totals.values())
        rows.append(
            ["", "Monthly Total"]
            + [format_paise_indian(month_totals[m]) for m in months]
            + [format_paise_indian(grand)]
        )
        return ReportResult(
            report_key="donor_summary_matrix",
            title=f"Donor Summary Matrix ({fy})",
            columns=["S.No", "Donor Name", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec", "Jan", "Feb", "Mar", "Total"],
            rows=rows,
            total_amount_paise=grand,
            record_count=len(by_donor),
        )

    def _ledger_book(self, account: str, dfrom: str | None, dto: str | None) -> ReportResult:
        col = "cash_delta_paise" if account == "cash" else "bank_delta_paise"
        clauses = [f"{col} != 0", "is_reversed = 0", "tx_type != 'reversal'"]
        params: dict[str, object] = {}
        if dfrom:
            clauses.append("tx_date >= :df")
            params["df"] = dfrom
        if dto:
            clauses.append("tx_date <= :dt")
            params["dt"] = dto
        where = "WHERE " + " AND ".join(clauses)
        with self.db.session_scope() as session:
            raw = session.execute(
                text(f"SELECT tx_date, tx_type, description, {col} FROM accounting_transactions {where} ORDER BY tx_date ASC, id ASC;"),
                params,
            ).fetchall()
        bal = 0
        rows: list[list[object]] = []
        for r in raw:
            delta = int(r[3])
            bal += delta
            rows.append([str(r[0]), str(r[1]), str(r[2]), format_paise_indian(delta), format_paise_indian(bal)])
        return ReportResult(
            report_key=f"{account}_book",
            title=f"{account.title()} Book",
            columns=["Date", "Type", "Description", "Amount", "Running Balance"],
            rows=rows,
            total_amount_paise=bal,
            record_count=len(rows),
        )

    def _student_assistance_history(self, f: ReportFilters, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["lifecycle_status != 'cancelled'", "COALESCE(student_name, '') != ''"]
        params: dict[str, object] = {}
        if dfrom:
            clauses.append("cheque_date >= :df")
            params["df"] = dfrom
        if dto:
            clauses.append("cheque_date <= :dt")
            params["dt"] = dto
        where = "WHERE " + " AND ".join(clauses)
        with self.db.session_scope() as session:
            raw = session.execute(
                text(
                    "SELECT student_name, cheque_date, cheque_number, cheque_category, payee_name, amount_paise "
                    f"FROM cheques {where} ORDER BY student_name ASC, cheque_date ASC;"
                ),
                params,
            ).fetchall()
        rows: list[list[object]] = [[str(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), format_paise_indian(int(r[5]))] for r in raw]
        tot = sum(int(r[5]) for r in raw)
        return ReportResult(
            report_key="student_assistance_history",
            title="Student-wise Educational Assistance History",
            columns=["Student", "Date", "Cheque No", "Category", "Payee", "Amount"],
            rows=rows,
            total_amount_paise=tot,
            record_count=len(rows),
        )

    def _educational_assistance_summary(self, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = [
            "(COALESCE(lifecycle_status,'draft') IN ('issued', 'cleared') OR status = 'issued' OR COALESCE(cleared_date, '') != '')",
            "COALESCE(lifecycle_status,'draft') != 'cancelled'",
            "cheque_category IN ('scholarship', 'institution', 'book_stationery', 'reimbursement')",
        ]
        params: dict[str, object] = {}
        if dfrom:
            clauses.append("cheque_date >= :df")
            params["df"] = dfrom
        if dto:
            clauses.append("cheque_date <= :dt")
            params["dt"] = dto
        where = "WHERE " + " AND ".join(clauses)
        with self.db.session_scope() as session:
            raw = session.execute(
                text(
                    "SELECT CASE "
                    "         WHEN cheque_category IN ('scholarship', 'institution') THEN 'Educational Assistance (Fee/Scholarship)' "
                    "         WHEN cheque_category = 'book_stationery' THEN 'Educational Assistance Books & Stationery' "
                    "         ELSE 'Educational Reimbursement' "
                    "       END AS grp, "
                    "       COUNT(*), COALESCE(SUM(amount_paise), 0) "
                    f"FROM cheques {where} GROUP BY grp ORDER BY grp;"
                ),
                params,
            ).fetchall()
        rows: list[list[object]] = [[str(r[0]), int(r[1]), format_paise_indian(int(r[2]))] for r in raw]
        total_all = sum(int(r[2]) for r in raw)
        return ReportResult(
            report_key="educational_assistance_summary",
            title="Educational Assistance Summary",
            columns=["Category", "Transaction Count", "Total Amount"],
            rows=rows,
            total_amount_paise=total_all,
            record_count=len(rows),
        )

    def _grouped_cheque_register(self, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["lifecycle_status != 'cancelled'"]
        params: dict[str, object] = {}
        if dfrom:
            clauses.append("cheque_date >= :df")
            params["df"] = dfrom
        if dto:
            clauses.append("cheque_date <= :dt")
            params["dt"] = dto
        where = "WHERE " + " AND ".join(clauses)
        with self.db.session_scope() as session:
            raw = session.execute(
                text(
                    "SELECT cheque_category, cheque_number, cheque_date, payee_name, COALESCE(remarks, ''), amount_paise "
                    f"FROM cheques {where} ORDER BY cheque_category ASC, cheque_date ASC;"
                ),
                params,
            ).fetchall()
        rows: list[list[object]] = [[str(idx), str(r[0]), str(r[1]), str(r[2]), str(r[3]), str(r[4]), format_paise_indian(int(r[5]))] for idx, r in enumerate(raw, start=1)]
        tot = sum(int(r[5]) for r in raw)
        return ReportResult(
            report_key="grouped_cheque_register",
            title="Grouped Cheque Issue Register",
            columns=["S.No", "Category", "Cheque No", "Date", "Payee", "Description", "Amount"],
            rows=rows,
            total_amount_paise=tot,
            record_count=len(rows),
        )

    def _contra_report(self, dfrom: str | None, dto: str | None) -> ReportResult:
        clauses = ["tx_type = 'contra'", "is_reversed = 0"]
        params: dict[str, object] = {}
        if dfrom:
            clauses.append("tx_date >= :df")
            params["df"] = dfrom
        if dto:
            clauses.append("tx_date <= :dt")
            params["dt"] = dto
        where = "WHERE " + " AND ".join(clauses)
        with self.db.session_scope() as session:
            raw = session.execute(
                text(f"SELECT tx_date, description, amount_paise, cash_delta_paise, bank_delta_paise FROM accounting_transactions {where} ORDER BY tx_date ASC;"),
                params,
            ).fetchall()
        rows: list[list[object]] = [[str(r[0]), str(r[1]), format_paise_indian(int(r[2])), format_paise_indian(int(r[3])), format_paise_indian(int(r[4]))] for r in raw]
        tot = sum(int(r[2]) for r in raw)
        return ReportResult(
            report_key="contra_report",
            title="Contra Transaction Report",
            columns=["Date", "Description", "Amount", "Cash Delta", "Bank Delta"],
            rows=rows,
            total_amount_paise=tot,
            record_count=len(rows),
        )

    def export_to_csv(self, actor: AuthenticatedUser, result: ReportResult, destination: Path) -> Path:
        """Export filtered report rows as UTF-8 with BOM CSV (preserves Tamil & English text)."""
        actor.require_permission(PERM_DATA_READ)
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)
        with dest.open("w", encoding="utf-8-sig", newline="") as handle:
            writer = csv.writer(handle)
            writer.writerow(result.columns)
            for row in result.rows:
                writer.writerow(row)
        self.audit.log_event(
            action="report_exported_csv",
            user_id=actor.id,
            entity_type="report",
            details={"report": result.report_key, "rows": result.record_count, "file": dest.name},
        )
        return dest

    def export_to_excel(self, actor: AuthenticatedUser, result: ReportResult, destination: Path) -> Path:
        """Export filtered report rows as formatted Excel (.xlsx) with column widths & totals."""
        actor.require_permission(PERM_DATA_READ)
        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)

        wb = Workbook()
        ws = wb.active
        ws.title = result.title[:31]

        header_font = Font(bold=True, color="FFFFFF")
        header_fill = PatternFill(start_color="18263D", end_color="18263D", fill_type="solid")

        ws.append(result.columns)
        for col_idx in range(1, len(result.columns) + 1):
            cell = ws.cell(row=1, column=col_idx)
            cell.font = header_font
            cell.fill = header_fill

        for row in result.rows:
            ws.append(row)
            cur_row = ws.max_row
            for amt_idx in result.amount_column_indices:
                ws.cell(row=cur_row, column=amt_idx + 1).number_format = "#,##0.00"

        if result.total_amount_paise is not None and result.amount_column_indices:
            total_row = [""] * len(result.columns)
            total_row[0] = "TOTAL"
            amt_col = result.amount_column_indices[0]
            total_row[amt_col] = _paise_to_rupees_float(result.total_amount_paise)
            ws.append(total_row)
            tr = ws.max_row
            ws.cell(row=tr, column=1).font = Font(bold=True)
            tcell = ws.cell(row=tr, column=amt_col + 1)
            tcell.font = Font(bold=True)
            tcell.number_format = "#,##0.00"

        for col_idx, col_name in enumerate(result.columns, start=1):
            max_len = len(str(col_name))
            for r in result.rows[:200]:
                if col_idx - 1 < len(r):
                    max_len = max(max_len, len(str(r[col_idx - 1])))
            ws.column_dimensions[get_column_letter(col_idx)].width = min(48, max(12, max_len + 4))

        wb.save(dest)
        self.audit.log_event(
            action="report_exported_excel",
            user_id=actor.id,
            entity_type="report",
            details={"report": result.report_key, "rows": result.record_count, "file": dest.name},
        )
        return dest

    def export_to_pdf(
        self,
        actor: AuthenticatedUser,
        result: ReportResult,
        destination: Path,
        *,
        filters: ReportFilters | None = None,
    ) -> Path:
        """Export filtered report rows as a multi-page ReportLab PDF supporting Tamil & English."""
        actor.require_permission(PERM_DATA_READ)
        from reportlab.lib import colors
        from reportlab.lib.pagesizes import A4, landscape
        from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
        from reportlab.lib.units import mm
        from reportlab.pdfbase import pdfmetrics
        from reportlab.pdfbase.ttfonts import TTFont
        from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

        dest = Path(destination)
        dest.parent.mkdir(parents=True, exist_ok=True)

        # Register a Unicode Windows font that supports Tamil + Latin scripts when available.
        font_name = "Helvetica"
        for candidate in (
            Path("C:/Windows/Fonts/Nirmala.ttf"),
            Path("C:/Windows/Fonts/NirmalaUI.ttf"),
            Path("C:/Windows/Fonts/arialuni.ttf"),
            Path("C:/Windows/Fonts/segoeui.ttf"),
        ):
            if candidate.is_file():
                try:
                    reg_name = "VishvadaanUnicode"
                    if reg_name not in pdfmetrics.getRegisteredFontNames():
                        pdfmetrics.registerFont(TTFont(reg_name, str(candidate)))
                    font_name = reg_name
                    break
                except Exception:
                    continue

        page_size = landscape(A4) if len(result.columns) >= 6 else A4
        doc = SimpleDocTemplate(
            str(dest),
            pagesize=page_size,
            leftMargin=14 * mm,
            rightMargin=14 * mm,
            topMargin=14 * mm,
            bottomMargin=16 * mm,
            title=result.title,
        )

        styles = getSampleStyleSheet()
        title_style = ParagraphStyle(
            "ReportTitle",
            parent=styles["Heading1"],
            fontName=font_name,
            fontSize=14,
            textColor=colors.HexColor("#18263D"),
            spaceAfter=4,
        )
        meta_style = ParagraphStyle(
            "ReportMeta",
            parent=styles["Normal"],
            fontName=font_name,
            fontSize=8.5,
            textColor=colors.HexColor("#475569"),
            spaceAfter=8,
        )
        cell_style = ParagraphStyle(
            "CellText",
            parent=styles["Normal"],
            fontName=font_name,
            fontSize=8,
            leading=10,
        )
        header_style = ParagraphStyle(
            "HeaderText",
            parent=styles["Normal"],
            fontName=font_name,
            fontSize=8.5,
            leading=10,
            textColor=colors.white,
        )

        f = filters or ReportFilters()
        gen_str = datetime.now(timezone.utc).strftime("%d-%m-%Y %H:%M UTC")
        meta_parts = [f"Generated: {gen_str}", f"Rows: {result.record_count}"]
        if f.financial_year:
            meta_parts.append(f"FY: {f.financial_year}")
        if f.date_from or f.date_to:
            meta_parts.append(f"Period: {f.date_from or '...'} to {f.date_to or '...'}")

        elements: list[Any] = [
            Paragraph(result.title, title_style),
            Paragraph("  |  ".join(meta_parts), meta_style),
        ]

        table_data: list[list[Any]] = [[Paragraph(str(c), header_style) for c in result.columns]]
        for row in result.rows:
            table_data.append([Paragraph(str(v), cell_style) for v in row])

        if result.total_amount_paise is not None and result.amount_column_indices:
            total_row = [""] * len(result.columns)
            total_row[0] = "TOTAL"
            total_row[result.amount_column_indices[0]] = format_paise_indian(result.total_amount_paise)
            table_data.append([Paragraph(f"<b>{v}</b>" if v else "", cell_style) for v in total_row])

        avail_w = page_size[0] - 28 * mm
        col_w = avail_w / max(1, len(result.columns))
        tbl = Table(table_data, colWidths=[col_w] * len(result.columns), repeatRows=1)
        tbl.setStyle(
            TableStyle(
                [
                    ("BACKGROUND", (0, 0), (-1, 0), colors.HexColor("#18263D")),
                    ("TEXTCOLOR", (0, 0), (-1, 0), colors.white),
                    ("GRID", (0, 0), (-1, -1), 0.4, colors.HexColor("#CBD5E1")),
                    ("ROWBACKGROUNDS", (0, 1), (-1, -1), [colors.white, colors.HexColor("#F8FAFC")]),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                ]
            )
        )
        elements.append(tbl)
        elements.append(Spacer(1, 6))

        def _draw_page_num(canvas_obj, _doc) -> None:
            canvas_obj.saveState()
            canvas_obj.setFont("Helvetica", 8)
            canvas_obj.drawRightString(page_size[0] - 14 * mm, 8 * mm, f"Page {canvas_obj.getPageNumber()}")
            canvas_obj.restoreState()

        doc.build(elements, onFirstPage=_draw_page_num, onLaterPages=_draw_page_num)
        self.audit.log_event(
            action="report_exported_pdf",
            user_id=actor.id,
            entity_type="report",
            details={"report": result.report_key, "rows": result.record_count, "file": dest.name},
        )
        return dest
