"""Phase 12.2: Accounting Foundation, Financial-Year Management & Classifications."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.permissions import PERM_DATA_WRITE, PERM_SETTINGS_MANAGE, AuthenticatedUser
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService


class AccountingError(ValueError):
    """Raised on invalid accounting operations, locked FYs, or duplicate postings."""


def fy_label_for_date(d: date) -> str:
    """Return Indian FY label (April 1 – March 31), e.g. '2026-27'."""
    start_year = d.year if d.month >= 4 else d.year - 1
    return f"{start_year}-{(start_year + 1) % 100:02d}"


def fy_date_bounds(fy_label: str) -> tuple[date, date]:
    """Return (start_date, end_date) for an FY label like '2026-27'."""
    parts = fy_label.strip().split("-")
    if len(parts) != 2 or not parts[0].isdigit():
        raise AccountingError(f"Invalid financial year label '{fy_label}'.")
    start_year = int(parts[0])
    return date(start_year, 4, 1), date(start_year + 1, 3, 31)


def next_fy_label(fy_label: str) -> str:
    start_date, _ = fy_date_bounds(fy_label)
    return f"{start_date.year + 1}-{(start_date.year + 2) % 100:02d}"


def accounting_week_bounds(d: date) -> tuple[date, date]:
    """Return (Sunday, Saturday) bounds for the accounting week containing ``d``."""
    # Python weekday(): Mon=0..Sun=6. Days since Sunday = (d.weekday() + 1) % 7
    days_since_sun = (d.weekday() + 1) % 7
    sunday = d - timedelta(days=days_since_sun)
    saturday = sunday + timedelta(days=6)
    return sunday, saturday


@dataclass(frozen=True)
class FinancialYearRecord:
    id: int
    fy_label: str
    start_date: str
    end_date: str
    is_locked: bool
    opening_cash_paise: int
    opening_bank_paise: int
    closed_at: str | None
    reopened_at: str | None


@dataclass(frozen=True)
class AccountingHeadRecord:
    id: int
    name: str
    category: str
    is_active: bool


@dataclass(frozen=True)
class TypeCodeRecord:
    id: int
    code: str
    label: str
    head_id: int | None
    head_name: str
    is_active: bool


@dataclass(frozen=True)
class DescriptionPresetRecord:
    id: int
    label: str
    head_id: int | None
    head_name: str
    is_active: bool


@dataclass(frozen=True)
class AccountingTransactionRecord:
    id: int
    financial_year: str
    tx_date: str
    tx_type: str
    account: str
    amount_paise: int
    cash_delta_paise: int
    bank_delta_paise: int
    type_code_id: int | None
    head_id: int | None
    description: str
    source_type: str | None
    source_id: int | None
    reversal_of_id: int | None
    is_reversed: bool
    created_at: str


@dataclass(frozen=True)
class AccountBalances:
    opening_cash_paise: int
    opening_bank_paise: int
    cash_delta_paise: int
    bank_delta_paise: int
    closing_cash_paise: int
    closing_bank_paise: int


DEFAULT_CLASSIFICATIONS: tuple[tuple[str, str, str], ...] = (
    ("ANN_FEE", "Annual Fees", "expense"),
    ("TERM_FEE", "Term Fees", "expense"),
    ("SEM_FEE", "Semester Fees", "expense"),
    ("BOOKS", "Books and Stationery", "expense"),
    ("EDU_REIMB", "Educational Reimbursement", "expense"),
    ("RENT", "Rent", "expense"),
    ("HONORARIUM", "Honorarium", "expense"),
    ("OFFICE_EXP", "Office Expenses", "expense"),
    ("BANK_CHG", "Bank Charges", "expense"),
    ("FD_TX", "FD Transactions", "fd"),
    ("CONTRA", "Cash / Bank Contra", "contra"),
    ("DONATION_INC", "Donation Income", "income"),
)


class AccountingService:
    """Reusable accounting foundation: FY management, classifications, posting & reversals."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    # ------------------------------------------------------------------
    # Financial Years
    # ------------------------------------------------------------------
    def ensure_financial_year(
        self,
        fy_label: str,
        *,
        opening_cash_paise: int = 0,
        opening_bank_paise: int = 0,
        session=None,
    ) -> FinancialYearRecord:
        start_d, end_d = fy_date_bounds(fy_label)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        def _run(sess):
            sess.execute(
                text(
                    "INSERT OR IGNORE INTO financial_years "
                    "(fy_label, start_date, end_date, is_locked, opening_cash_paise, opening_bank_paise, created_at) "
                    "VALUES (:fy, :sd, :ed, 0, :oc, :ob, :now);"
                ),
                {
                    "fy": fy_label,
                    "sd": start_d.isoformat(),
                    "ed": end_d.isoformat(),
                    "oc": int(opening_cash_paise),
                    "ob": int(opening_bank_paise),
                    "now": now,
                },
            )
            return sess.execute(
                text(
                    "SELECT id, fy_label, start_date, end_date, is_locked, "
                    "       opening_cash_paise, opening_bank_paise, closed_at, reopened_at "
                    "FROM financial_years WHERE fy_label = :fy;"
                ),
                {"fy": fy_label},
            ).fetchone()

        if session is not None:
            row = _run(session)
        else:
            with self.db.session_scope() as sess:
                row = _run(sess)
        assert row is not None
        return FinancialYearRecord(
            id=int(row[0]),
            fy_label=str(row[1]),
            start_date=str(row[2]),
            end_date=str(row[3]),
            is_locked=bool(row[4]),
            opening_cash_paise=int(row[5]),
            opening_bank_paise=int(row[6]),
            closed_at=str(row[7]) if row[7] else None,
            reopened_at=str(row[8]) if row[8] else None,
        )

    def list_financial_years(self) -> list[FinancialYearRecord]:
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT id, fy_label, start_date, end_date, is_locked, "
                    "       opening_cash_paise, opening_bank_paise, closed_at, reopened_at "
                    "FROM financial_years ORDER BY start_date DESC;"
                )
            ).fetchall()
        return [
            FinancialYearRecord(
                id=int(r[0]),
                fy_label=str(r[1]),
                start_date=str(r[2]),
                end_date=str(r[3]),
                is_locked=bool(r[4]),
                opening_cash_paise=int(r[5]),
                opening_bank_paise=int(r[6]),
                closed_at=str(r[7]) if r[7] else None,
                reopened_at=str(r[8]) if r[8] else None,
            )
            for r in rows
        ]

    def is_fy_locked(self, fy_label: str, *, session=None) -> bool:
        if session is not None:
            val = session.execute(
                text("SELECT is_locked FROM financial_years WHERE fy_label = :fy;"),
                {"fy": fy_label},
            ).scalar_one_or_none()
            return bool(val) if val is not None else False
        with self.db.session_scope() as sess:
            val = sess.execute(
                text("SELECT is_locked FROM financial_years WHERE fy_label = :fy;"),
                {"fy": fy_label},
            ).scalar_one_or_none()
        return bool(val) if val is not None else False

    def set_opening_balances(
        self,
        actor: AuthenticatedUser,
        fy_label: str,
        *,
        opening_cash_paise: int,
        opening_bank_paise: int,
    ) -> FinancialYearRecord:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        self.ensure_financial_year(fy_label)
        if self.is_fy_locked(fy_label):
            raise AccountingError(f"Financial year {fy_label} is locked.")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "UPDATE financial_years "
                    "SET opening_cash_paise = :oc, opening_bank_paise = :ob "
                    "WHERE fy_label = :fy;"
                ),
                {"oc": int(opening_cash_paise), "ob": int(opening_bank_paise), "fy": fy_label},
            )
        self.audit.log_event(
            action="fy_opening_balances_set",
            user_id=actor.id,
            entity_type="financial_year",
            details={"fy": fy_label, "opening_cash_paise": opening_cash_paise, "opening_bank_paise": opening_bank_paise},
        )
        return self.ensure_financial_year(fy_label)

    def close_financial_year(
        self,
        actor: AuthenticatedUser,
        fy_label: str,
        *,
        carry_forward: bool = True,
    ) -> FinancialYearRecord:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        self.ensure_financial_year(fy_label)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        balances = self.get_balances(fy_label)
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "UPDATE financial_years "
                    "SET is_locked = 1, closed_at = :now, closed_by = :uid "
                    "WHERE fy_label = :fy;"
                ),
                {"now": now, "uid": actor.id, "fy": fy_label},
            )
        if carry_forward:
            nxt = next_fy_label(fy_label)
            self.ensure_financial_year(
                nxt,
                opening_cash_paise=balances.closing_cash_paise,
                opening_bank_paise=balances.closing_bank_paise,
            )
            with self.db.session_scope() as session:
                for cat in ("CP", "BP", "CONTRA", "BR", "OTHERS"):
                    session.execute(
                        text(
                            "INSERT OR IGNORE INTO voucher_sequences (financial_year, category, next_sequence) "
                            "VALUES (:fy, :cat, 1);"
                        ),
                        {"fy": nxt, "cat": cat},
                    )
        self.audit.log_event(
            action="fy_closed",
            user_id=actor.id,
            entity_type="financial_year",
            details={"fy": fy_label, "carry_forward": carry_forward},
        )
        return self.ensure_financial_year(fy_label)

    def reopen_financial_year(
        self,
        actor: AuthenticatedUser,
        fy_label: str,
        *,
        reason: str,
    ) -> FinancialYearRecord:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        if not (reason or "").strip():
            raise AccountingError("A reason is required to reopen a locked financial year.")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "UPDATE financial_years "
                    "SET is_locked = 0, reopened_at = :now, reopened_by = :uid "
                    "WHERE fy_label = :fy;"
                ),
                {"now": now, "uid": actor.id, "fy": fy_label},
            )
        self.audit.log_event(
            action="fy_reopened",
            user_id=actor.id,
            entity_type="financial_year",
            details={"fy": fy_label, "reason": reason.strip()},
        )
        return self.ensure_financial_year(fy_label)

    # ------------------------------------------------------------------
    # Classifications (Heads, Type Codes, Description Presets)
    # ------------------------------------------------------------------
    def seed_default_classifications(self, actor: AuthenticatedUser) -> None:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            for code, label, category in DEFAULT_CLASSIFICATIONS:
                session.execute(
                    text(
                        "INSERT OR IGNORE INTO accounting_heads (name, category, is_active, created_at) "
                        "VALUES (:name, :cat, 1, :now);"
                    ),
                    {"name": label, "cat": category, "now": now},
                )
                head_id = session.execute(
                    text("SELECT id FROM accounting_heads WHERE name = :name;"),
                    {"name": label},
                ).scalar_one()
                session.execute(
                    text(
                        "INSERT OR IGNORE INTO transaction_type_codes (code, label, head_id, is_active, created_at) "
                        "VALUES (:code, :lbl, :hid, 1, :now);"
                    ),
                    {"code": code, "lbl": label, "hid": int(head_id), "now": now},
                )

    def create_head(self, actor: AuthenticatedUser, *, name: str, category: str) -> AccountingHeadRecord:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO accounting_heads (name, category, is_active, created_at) "
                    "VALUES (:name, :cat, 1, :now);"
                ),
                {"name": name.strip(), "cat": category, "now": now},
            )
            row = session.execute(
                text("SELECT id, name, category, is_active FROM accounting_heads WHERE name = :name;"),
                {"name": name.strip()},
            ).fetchone()
        assert row is not None
        return AccountingHeadRecord(id=int(row[0]), name=str(row[1]), category=str(row[2]), is_active=bool(row[3]))

    def list_heads(self) -> list[AccountingHeadRecord]:
        with self.db.session_scope() as session:
            rows = session.execute(
                text("SELECT id, name, category, is_active FROM accounting_heads ORDER BY name;")
            ).fetchall()
        return [AccountingHeadRecord(id=int(r[0]), name=str(r[1]), category=str(r[2]), is_active=bool(r[3])) for r in rows]

    def update_head(
        self,
        actor: AuthenticatedUser,
        head_id: int,
        *,
        name: str | None = None,
        category: str | None = None,
        is_active: bool | None = None,
    ) -> AccountingHeadRecord:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT id, name, category, is_active FROM accounting_heads WHERE id = :id;"),
                {"id": head_id},
            ).fetchone()
            if row is None:
                raise AccountingError(f"Accounting head {head_id} not found.")
            new_name = name.strip() if name is not None else str(row[1])
            new_cat = category if category is not None else str(row[2])
            if new_cat not in ("income", "expense", "asset", "transfer"):
                raise AccountingError("Invalid accounting head category.")
            new_active = (1 if is_active else 0) if is_active is not None else int(row[3])
            session.execute(
                text("UPDATE accounting_heads SET name = :n, category = :c, is_active = :a WHERE id = :id;"),
                {"n": new_name, "c": new_cat, "a": new_active, "id": head_id},
            )
            updated = session.execute(
                text("SELECT id, name, category, is_active FROM accounting_heads WHERE id = :id;"),
                {"id": head_id},
            ).fetchone()
        assert updated is not None
        return AccountingHeadRecord(id=int(updated[0]), name=str(updated[1]), category=str(updated[2]), is_active=bool(updated[3]))

    def delete_head(self, actor: AuthenticatedUser, head_id: int) -> None:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        with self.db.session_scope() as session:
            used = session.execute(
                text("SELECT COUNT(*) FROM accounting_transactions WHERE head_id = :id;"),
                {"id": head_id},
            ).scalar_one()
            if used and int(used) > 0:
                raise AccountingError("Cannot delete accounting head referenced by transactions; deactivate it instead.")
            session.execute(text("DELETE FROM accounting_heads WHERE id = :id;"), {"id": head_id})

    def create_type_code(
        self,
        actor: AuthenticatedUser,
        *,
        code: str,
        label: str,
        head_id: int | None = None,
    ) -> TypeCodeRecord:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO transaction_type_codes (code, label, head_id, is_active, created_at) "
                    "VALUES (:code, :lbl, :hid, 1, :now);"
                ),
                {"code": code.strip().upper(), "lbl": label.strip(), "hid": head_id, "now": now},
            )
        return [t for t in self.list_type_codes() if t.code == code.strip().upper()][0]

    def list_type_codes(self) -> list[TypeCodeRecord]:
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT t.id, t.code, t.label, t.head_id, COALESCE(h.name, ''), t.is_active "
                    "FROM transaction_type_codes t "
                    "LEFT JOIN accounting_heads h ON h.id = t.head_id "
                    "ORDER BY t.code;"
                )
            ).fetchall()
        return [
            TypeCodeRecord(
                id=int(r[0]),
                code=str(r[1]),
                label=str(r[2]),
                head_id=int(r[3]) if r[3] is not None else None,
                head_name=str(r[4]),
                is_active=bool(r[5]),
            )
            for r in rows
        ]

    def update_type_code(
        self,
        actor: AuthenticatedUser,
        type_code_id: int,
        *,
        code: str | None = None,
        label: str | None = None,
        head_id: int | None = None,
        is_active: bool | None = None,
    ) -> TypeCodeRecord:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT id, code, label, head_id, is_active FROM transaction_type_codes WHERE id = :id;"),
                {"id": type_code_id},
            ).fetchone()
            if row is None:
                raise AccountingError(f"Type code {type_code_id} not found.")
            new_code = code.strip().upper() if code is not None else str(row[1])
            new_label = label.strip() if label is not None else str(row[2])
            new_head = head_id if head_id is not None else row[3]
            new_active = (1 if is_active else 0) if is_active is not None else int(row[4])
            session.execute(
                text(
                    "UPDATE transaction_type_codes SET code = :c, label = :l, head_id = :h, is_active = :a WHERE id = :id;"
                ),
                {"c": new_code, "l": new_label, "h": new_head, "a": new_active, "id": type_code_id},
            )
        return [t for t in self.list_type_codes() if t.id == type_code_id][0]

    def delete_type_code(self, actor: AuthenticatedUser, type_code_id: int) -> None:
        actor.require_permission(PERM_SETTINGS_MANAGE)
        with self.db.session_scope() as session:
            used = session.execute(
                text("SELECT COUNT(*) FROM accounting_transactions WHERE type_code_id = :id;"),
                {"id": type_code_id},
            ).scalar_one()
            if used and int(used) > 0:
                raise AccountingError("Cannot delete type code referenced by transactions; deactivate it instead.")
            session.execute(text("DELETE FROM transaction_type_codes WHERE id = :id;"), {"id": type_code_id})

    # ------------------------------------------------------------------
    # Posting, Reversals & Balances
    # ------------------------------------------------------------------
    def post_transaction(
        self,
        actor: AuthenticatedUser,
        *,
        tx_date: str,
        tx_type: str,
        account: str,
        amount_paise: int,
        cash_delta_paise: int,
        bank_delta_paise: int,
        description: str = "",
        type_code_id: int | None = None,
        head_id: int | None = None,
        source_type: str | None = None,
        source_id: int | None = None,
        session=None,
    ) -> AccountingTransactionRecord:
        actor.require_permission(PERM_DATA_WRITE)
        if amount_paise <= 0:
            raise AccountingError("Transaction amount must be positive integer paise.")
        d = date.fromisoformat(tx_date)
        fy = fy_label_for_date(d)
        self.ensure_financial_year(fy, session=session)
        if self.is_fy_locked(fy, session=session):
            raise AccountingError(f"Cannot post to locked financial year {fy}.")

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        def _insert(sess) -> int:
            res = sess.execute(
                text(
                    "INSERT INTO accounting_transactions "
                    "(financial_year, tx_date, tx_type, account, amount_paise, "
                    " cash_delta_paise, bank_delta_paise, type_code_id, head_id, description, "
                    " source_type, source_id, created_by, created_at) "
                    "VALUES (:fy, :dt, :ttype, :acct, :amt, :cd, :bd, :tcid, :hid, :desc, "
                    "        :stype, :sid, :uid, :now);"
                ),
                {
                    "fy": fy,
                    "dt": tx_date,
                    "ttype": tx_type,
                    "acct": account,
                    "amt": int(amount_paise),
                    "cd": int(cash_delta_paise),
                    "bd": int(bank_delta_paise),
                    "tcid": type_code_id,
                    "hid": head_id,
                    "desc": description.strip(),
                    "stype": source_type,
                    "sid": source_id,
                    "uid": actor.id,
                    "now": now,
                },
            )
            return int(res.lastrowid)

        try:
            if session is not None:
                tx_id = _insert(session)
            else:
                with self.db.session_scope() as sess:
                    tx_id = _insert(sess)
        except IntegrityError as exc:
            raise AccountingError(
                f"Duplicate posting prevented for source ({source_type}, {source_id}, {tx_type})."
            ) from exc

        if session is None:
            self.audit.log_event(
                action="accounting_tx_posted",
                user_id=actor.id,
                entity_type="accounting_transaction",
                entity_id=tx_id,
                details={"fy": fy, "tx_type": tx_type, "amount_paise": amount_paise},
            )
        return self.get_transaction(tx_id, session=session)

    def reverse_transaction(
        self,
        actor: AuthenticatedUser,
        tx_id: int,
        *,
        reason: str,
        session=None,
    ) -> AccountingTransactionRecord:
        actor.require_permission(PERM_DATA_WRITE)
        if not (reason or "").strip():
            raise AccountingError("A reversal reason is required.")
        orig = self.get_transaction(tx_id, session=session)
        if orig.is_reversed:
            raise AccountingError(f"Transaction {tx_id} has already been reversed.")
        if self.is_fy_locked(orig.financial_year, session=session):
            raise AccountingError(f"Cannot reverse transaction in locked financial year {orig.financial_year}.")

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        def _rev(sess) -> int:
            sess.execute(
                text("UPDATE accounting_transactions SET is_reversed = 1 WHERE id = :id;"),
                {"id": tx_id},
            )
            res = sess.execute(
                text(
                    "INSERT INTO accounting_transactions "
                    "(financial_year, tx_date, tx_type, account, amount_paise, "
                    " cash_delta_paise, bank_delta_paise, type_code_id, head_id, description, "
                    " reversal_of_id, created_by, created_at) "
                    "VALUES (:fy, :dt, 'reversal', :acct, :amt, :cd, :bd, :tcid, :hid, :desc, "
                    "        :rev_of, :uid, :now);"
                ),
                {
                    "fy": orig.financial_year,
                    "dt": orig.tx_date,
                    "acct": orig.account,
                    "amt": orig.amount_paise,
                    "cd": -orig.cash_delta_paise,
                    "bd": -orig.bank_delta_paise,
                    "tcid": orig.type_code_id,
                    "hid": orig.head_id,
                    "desc": f"REVERSAL of #{tx_id}: {reason.strip()}",
                    "rev_of": tx_id,
                    "uid": actor.id,
                    "now": now,
                },
            )
            return int(res.lastrowid)

        if session is not None:
            rev_id = _rev(session)
        else:
            with self.db.session_scope() as sess:
                rev_id = _rev(sess)
        if session is None:
            self.audit.log_event(
                action="accounting_tx_reversed",
                user_id=actor.id,
                entity_type="accounting_transaction",
                entity_id=rev_id,
                details={"reversal_of_id": tx_id, "reason": reason.strip()},
            )
        return self.get_transaction(rev_id, session=session)

    def get_transaction(self, tx_id: int, *, session=None) -> AccountingTransactionRecord:
        def _fetch(sess):
            return sess.execute(
                text(
                    "SELECT id, financial_year, tx_date, tx_type, account, amount_paise, "
                    "       cash_delta_paise, bank_delta_paise, type_code_id, head_id, description, "
                    "       source_type, source_id, reversal_of_id, is_reversed, created_at "
                    "FROM accounting_transactions WHERE id = :id;"
                ),
                {"id": tx_id},
            ).fetchone()

        if session is not None:
            r = _fetch(session)
        else:
            with self.db.session_scope() as sess:
                r = _fetch(sess)
        if r is None:
            raise AccountingError(f"Accounting transaction {tx_id} not found.")
        return self._row_to_tx(r)

    def _row_to_tx(self, r: object) -> AccountingTransactionRecord:
        return AccountingTransactionRecord(
            id=int(r[0]),
            financial_year=str(r[1]),
            tx_date=str(r[2]),
            tx_type=str(r[3]),
            account=str(r[4]),
            amount_paise=int(r[5]),
            cash_delta_paise=int(r[6]),
            bank_delta_paise=int(r[7]),
            type_code_id=int(r[8]) if r[8] is not None else None,
            head_id=int(r[9]) if r[9] is not None else None,
            description=str(r[10]),
            source_type=str(r[11]) if r[11] is not None else None,
            source_id=int(r[12]) if r[12] is not None else None,
            reversal_of_id=int(r[13]) if r[13] is not None else None,
            is_reversed=bool(r[14]),
            created_at=str(r[15]),
        )

    def list_transactions(
        self,
        *,
        fy_label: str | None = None,
        account: str | None = None,
        tx_type: str | None = None,
        query: str = "",
        start_date: str | None = None,
        end_date: str | None = None,
    ) -> list[AccountingTransactionRecord]:
        clauses: list[str] = []
        params: dict[str, object] = {}
        if fy_label and fy_label != "ALL":
            clauses.append("financial_year = :fy")
            params["fy"] = fy_label
        if account == "cash":
            clauses.append("cash_delta_paise != 0")
        elif account == "bank":
            clauses.append("bank_delta_paise != 0")
        if tx_type:
            clauses.append("tx_type = :ttype")
            params["ttype"] = tx_type
        if query.strip():
            clauses.append("LOWER(description) LIKE :q")
            params["q"] = f"%{query.strip().lower()}%"
        if start_date:
            clauses.append("tx_date >= :sd")
            params["sd"] = start_date
        if end_date:
            clauses.append("tx_date <= :ed")
            params["ed"] = end_date

        where = ("WHERE " + " AND ".join(clauses)) if clauses else ""
        sql = (
            "SELECT id, financial_year, tx_date, tx_type, account, amount_paise, "
            "       cash_delta_paise, bank_delta_paise, type_code_id, head_id, description, "
            "       source_type, source_id, reversal_of_id, is_reversed, created_at "
            f"FROM accounting_transactions {where} ORDER BY tx_date ASC, id ASC;"
        )
        with self.db.session_scope() as session:
            rows = session.execute(text(sql), params).fetchall()
        return [self._row_to_tx(r) for r in rows]

    def get_balances(self, fy_label: str | None = None) -> AccountBalances:
        with self.db.session_scope() as session:
            if fy_label:
                fy_row = session.execute(
                    text("SELECT opening_cash_paise, opening_bank_paise FROM financial_years WHERE fy_label = :fy;"),
                    {"fy": fy_label},
                ).fetchone()
                oc = int(fy_row[0]) if fy_row else 0
                ob = int(fy_row[1]) if fy_row else 0
                tx_row = session.execute(
                    text(
                        "SELECT COALESCE(SUM(cash_delta_paise), 0), COALESCE(SUM(bank_delta_paise), 0) "
                        "FROM accounting_transactions WHERE financial_year = :fy;"
                    ),
                    {"fy": fy_label},
                ).fetchone()
            else:
                fy_row = session.execute(
                    text("SELECT COALESCE(SUM(opening_cash_paise), 0), COALESCE(SUM(opening_bank_paise), 0) FROM financial_years;")
                ).fetchone()
                oc = int(fy_row[0]) if fy_row else 0
                ob = int(fy_row[1]) if fy_row else 0
                tx_row = session.execute(
                    text("SELECT COALESCE(SUM(cash_delta_paise), 0), COALESCE(SUM(bank_delta_paise), 0) FROM accounting_transactions;")
                ).fetchone()
        cd = int(tx_row[0]) if tx_row else 0
        bd = int(tx_row[1]) if tx_row else 0
        return AccountBalances(
            opening_cash_paise=oc,
            opening_bank_paise=ob,
            cash_delta_paise=cd,
            bank_delta_paise=bd,
            closing_cash_paise=oc + cd,
            closing_bank_paise=ob + bd,
        )

    def detect_contra_anomalies(self, actor: AuthenticatedUser) -> dict[str, list[dict]]:
        """Detect duplicate Contra postings and misclassified self-cheque BP vouchers."""
        actor.require_permission(PERM_SETTINGS_MANAGE)
        dup_contras: list[dict] = []
        misclassified_bp: list[dict] = []
        with self.db.session_scope() as session:
            # 1. Duplicate non-reversed Contra postings sharing (financial_year, tx_date, amount_paise, source_type, source_id)
            rows = session.execute(
                text(
                    "SELECT id, financial_year, tx_date, amount_paise, COALESCE(source_type, ''), COALESCE(source_id, ''), description "
                    "FROM accounting_transactions "
                    "WHERE tx_type = 'contra' AND is_reversed = 0 "
                    "ORDER BY id ASC;"
                )
            ).fetchall()
            seen: dict[tuple[str, str, int, str, str], int] = {}
            auto_keys: dict[tuple[str, str, int], int] = {}
            for r in rows:
                fy, dt, amt, stype, src_id, desc = str(r[1]), str(r[2]), int(r[3]), str(r[4]).strip().lower(), str(r[5]).strip(), str(r[6])
                if stype == "cheque_contra":
                    auto_keys[(fy, dt, amt)] = int(r[0])
                if src_id:
                    key = (fy, dt, amt, stype, src_id)
                    if key in seen:
                        dup_contras.append(
                            {
                                "tx_id": int(r[0]),
                                "original_tx_id": seen[key],
                                "fy_label": fy,
                                "tx_date": dt,
                                "amount_paise": amt,
                                "reference_no": src_id,
                                "description": desc,
                            }
                        )
                    else:
                        seen[key] = int(r[0])
            # Also flag manual Contra entries (no source_id) that duplicate an automatic cheque_contra
            for r in rows:
                fy, dt, amt, stype, src_id, desc = str(r[1]), str(r[2]), int(r[3]), str(r[4]).strip().lower(), str(r[5]).strip(), str(r[6])
                if not src_id and not stype and (fy, dt, amt) in auto_keys:
                    dup_contras.append(
                        {
                            "tx_id": int(r[0]),
                            "original_tx_id": auto_keys[(fy, dt, amt)],
                            "fy_label": fy,
                            "tx_date": dt,
                            "amount_paise": amt,
                            "reference_no": "manual_dup_of_cheque_contra",
                            "description": desc,
                        }
                    )

            # 2. Misclassified self-cheque BP vouchers
            vrows = session.execute(
                text(
                    "SELECT id, voucher_number, voucher_date, payee_or_source, amount_paise, financial_year "
                    "FROM vouchers "
                    "WHERE category = 'BP' AND status != 'cancelled' "
                    "AND LOWER(payee_or_source) LIKE '%self%';"
                )
            ).fetchall()
            for vr in vrows:
                misclassified_bp.append(
                    {
                        "voucher_id": int(vr[0]),
                        "voucher_number": str(vr[1]),
                        "voucher_date": str(vr[2]),
                        "payee_or_source": str(vr[3]),
                        "amount_paise": int(vr[4]),
                        "financial_year": str(vr[5]),
                    }
                )
        return {"duplicate_contras": dup_contras, "misclassified_bp_vouchers": misclassified_bp}

    def apply_contra_corrections(
        self,
        actor: AuthenticatedUser,
        *,
        duplicate_tx_ids: list[int] | None = None,
        misclassified_voucher_ids: list[int] | None = None,
    ) -> dict[str, int]:
        """Audited administrator-approved correction of duplicate Contras and misclassified self-cheque BP vouchers."""
        actor.require_permission(PERM_SETTINGS_MANAGE)
        reversed_count = 0
        reclassified_count = 0
        for tx_id in duplicate_tx_ids or []:
            self.reverse_transaction(actor, int(tx_id), reason="Admin-approved duplicate Contra reversal")
            reversed_count += 1
        if misclassified_voucher_ids:
            now = _utc_now()
            with self.db.session_scope() as session:
                for vid in misclassified_voucher_ids:
                    v_fy = session.execute(
                        text("SELECT financial_year FROM vouchers WHERE id = :id;"),
                        {"id": int(vid)},
                    ).scalar()
                    if v_fy:
                        self._ensure_fy_open(str(v_fy), session=session)
                    session.execute(
                        text("UPDATE vouchers SET category = 'CONTRA', updated_at = :now WHERE id = :id AND category = 'BP';"),
                        {"now": now, "id": int(vid)},
                    )
                    reclassified_count += 1
            self.audit.log(
                actor_user_id=actor.id,
                actor_username=actor.username,
                action="contra_bp_reclassification",
                entity_type="voucher",
                entity_id=",".join(str(v) for v in misclassified_voucher_ids),
                details={"reclassified_count": reclassified_count},
            )
        return {"reversed_contras": reversed_count, "reclassified_vouchers": reclassified_count}

    def detect_missing_cheque_postings(self, actor: AuthenticatedUser) -> list[dict]:
        """Detect issued/cleared non-cancelled cheques that have no active ledger posting."""
        actor.require_permission(PERM_SETTINGS_MANAGE)
        missing: list[dict] = []
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT c.id, c.cheque_number, c.cheque_date, c.payee_name, c.amount_paise, "
                    "       COALESCE(c.cheque_category, 'scholarship') "
                    "FROM cheques c "
                    "WHERE COALESCE(c.lifecycle_status, 'draft') != 'cancelled' "
                    "  AND (c.status = 'issued' OR COALESCE(c.lifecycle_status, 'draft') IN ('issued', 'cleared') OR COALESCE(c.cleared_date, '') != '') "
                    "  AND NOT EXISTS ("
                    "      SELECT 1 FROM accounting_transactions t "
                    "      WHERE t.is_reversed = 0 AND t.source_type IN ('cheque', 'cheque_contra') "
                    "        AND t.source_id = CAST(c.id AS TEXT)"
                    "  ) "
                    "  AND NOT EXISTS ("
                    "      SELECT 1 FROM vouchers v "
                    "      WHERE v.voucher_number = c.voucher_ref AND v.status != 'cancelled'"
                    "  ) "
                    "ORDER BY c.id ASC;"
                )
            ).fetchall()
            for r in rows:
                missing.append(
                    {
                        "cheque_id": int(r[0]),
                        "cheque_number": str(r[1]),
                        "cheque_date": str(r[2]),
                        "payee_name": str(r[3]),
                        "amount_paise": int(r[4]),
                        "cheque_category": str(r[5]),
                    }
                )
        return missing

    def apply_cheque_posting_reconciliation(
        self,
        actor: AuthenticatedUser,
        *,
        cheque_ids: list[int],
    ) -> int:
        """Post missing ledger entries for confirmed issued cheques (idempotent, audited)."""
        actor.require_permission(PERM_SETTINGS_MANAGE)
        posted = 0
        for cid in cheque_ids:
            with self.db.session_scope() as session:
                r = session.execute(
                    text(
                        "SELECT id, cheque_number, cheque_date, payee_name, amount_paise, "
                        "       COALESCE(cheque_category, 'scholarship') "
                        "FROM cheques WHERE id = :id;"
                    ),
                    {"id": int(cid)},
                ).fetchone()
                if r is None:
                    continue
                cat = str(r[5]).strip().lower()
                is_self = cat == "self"
                tx_type = "contra" if is_self else "expense"
                src_type = "cheque_contra" if is_self else "cheque"
                amt = int(r[4])
                cash_delta = amt if is_self else 0
                bank_delta = -amt
                self.post_transaction(
                    actor,
                    tx_date=str(r[2]),
                    tx_type=tx_type,
                    account="contra" if is_self else "bank",
                    amount_paise=amt,
                    cash_delta_paise=cash_delta,
                    bank_delta_paise=bank_delta,
                    description=f"Reconciled issued cheque {r[1]} - {r[3]}",
                    source_type=src_type,
                    source_id=str(r[0]),
                )
                posted += 1
        return posted
