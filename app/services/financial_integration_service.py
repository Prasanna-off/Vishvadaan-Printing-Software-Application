"""Phase 12.5: Financial Module Integration (Donations, Cheques, Vouchers, Contra & Students)."""

from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy import text

from app.core.permissions import PERM_DATA_WRITE, AuthenticatedUser
from app.infrastructure.database import DatabaseManager
from app.services.accounting_service import AccountingService, AccountingTransactionRecord


@dataclass(slots=True)
class BulkResult:
    succeeded: int = 0
    skipped: int = 0
    failed: int = 0
    messages: list[str] = field(default_factory=list)

    def summary_text(self, action_label: str) -> str:
        lines = [
            f"{action_label} complete:",
            f"  • Succeeded: {self.succeeded}",
            f"  • Skipped: {self.skipped}",
            f"  • Failed: {self.failed}",
        ]
        if self.messages:
            lines.append("")
            lines.extend(self.messages[:15])
            if len(self.messages) > 15:
                lines.append(f"... and {len(self.messages) - 15} more.")
        return "\n".join(lines)


class FinancialIntegrationService:
    """Coordinates Donations, Cheques, and Vouchers with AccountingService without double counting."""

    def __init__(self, db: DatabaseManager, accounting: AccountingService) -> None:
        self.db = db
        self.accounting = accounting

    def post_donation(
        self,
        actor: AuthenticatedUser,
        *,
        donation_id: int,
        tx_date: str,
        amount_paise: int,
        payment_mode: str,
        description: str = "",
        session=None,
    ) -> AccountingTransactionRecord:
        is_cash = payment_mode.strip().lower() == "cash"
        return self.accounting.post_transaction(
            actor,
            tx_date=tx_date,
            tx_type="income",
            account="cash" if is_cash else "bank",
            amount_paise=amount_paise,
            cash_delta_paise=amount_paise if is_cash else 0,
            bank_delta_paise=0 if is_cash else amount_paise,
            description=description or f"Donation #{donation_id}",
            source_type="donation",
            source_id=donation_id,
            session=session,
        )

    def reverse_donation(
        self,
        actor: AuthenticatedUser,
        *,
        donation_id: int,
        reason: str,
        session=None,
    ) -> AccountingTransactionRecord | None:
        def _find(sess):
            return sess.execute(
                text(
                    "SELECT id FROM accounting_transactions "
                    "WHERE (source_type = 'donation' OR source_type LIKE 'donation_rev_%') "
                    "  AND source_id = :did AND is_reversed = 0;"
                ),
                {"did": donation_id},
            ).fetchone()

        if session is not None:
            row = _find(session)
        else:
            with self.db.session_scope() as sess:
                row = _find(sess)
        if row is None:
            return None
        return self.accounting.reverse_transaction(actor, int(row[0]), reason=reason, session=session)

    def repost_donation_on_edit(
        self,
        actor: AuthenticatedUser,
        *,
        donation_id: int,
        tx_date: str,
        amount_paise: int,
        payment_mode: str,
        description: str = "",
        session=None,
    ) -> AccountingTransactionRecord:
        rev = self.reverse_donation(actor, donation_id=donation_id, reason="Donation edited", session=session)
        is_cash = payment_mode.strip().lower() == "cash"
        source_type = f"donation_rev_{rev.id}" if rev is not None else "donation"
        return self.accounting.post_transaction(
            actor,
            tx_date=tx_date,
            tx_type="income",
            account="cash" if is_cash else "bank",
            amount_paise=amount_paise,
            cash_delta_paise=amount_paise if is_cash else 0,
            bank_delta_paise=0 if is_cash else amount_paise,
            description=description or f"Donation #{donation_id}",
            source_type=source_type,
            source_id=donation_id,
            session=session,
        )

    def post_cheque_issued(
        self,
        actor: AuthenticatedUser,
        *,
        cheque_id: int,
        tx_date: str,
        amount_paise: int,
        cheque_category: str,
        description: str = "",
        session=None,
    ) -> AccountingTransactionRecord:
        is_self = cheque_category.strip().lower() == "self"
        if is_self:
            return self.accounting.post_transaction(
                actor,
                tx_date=tx_date,
                tx_type="contra",
                account="both",
                amount_paise=amount_paise,
                cash_delta_paise=amount_paise,
                bank_delta_paise=-amount_paise,
                description=description or f"Self-cheque withdrawal #{cheque_id}",
                source_type="cheque_contra",
                source_id=cheque_id,
                session=session,
            )
        return self.accounting.post_transaction(
            actor,
            tx_date=tx_date,
            tx_type="expense",
            account="bank",
            amount_paise=amount_paise,
            cash_delta_paise=0,
            bank_delta_paise=-amount_paise,
            description=description or f"Cheque issued #{cheque_id}",
            source_type="cheque_issue",
            source_id=cheque_id,
            session=session,
        )

    def cancel_issued_cheque(
        self, actor: AuthenticatedUser, *, cheque_id: int, reason: str, session=None
    ) -> AccountingTransactionRecord | None:
        def _find(sess):
            return sess.execute(
                text(
                    "SELECT id FROM accounting_transactions "
                    "WHERE source_type IN ('cheque_issue', 'cheque_contra') "
                    "  AND source_id = :cid AND is_reversed = 0;"
                ),
                {"cid": cheque_id},
            ).fetchone()

        if session is not None:
            row = _find(session)
        else:
            with self.db.session_scope() as sess:
                row = _find(sess)
        if row is None:
            return None
        return self.accounting.reverse_transaction(actor, int(row[0]), reason=reason, session=session)

    def post_cash_voucher(
        self,
        actor: AuthenticatedUser,
        *,
        voucher_id: int,
        tx_date: str,
        amount_paise: int,
        cheque_id: int | None = None,
        description: str = "",
        session=None,
    ) -> AccountingTransactionRecord | None:
        # Bank vouchers linked to cheques must NOT duplicate cheque accounting entries.
        if cheque_id is not None:
            return None
        return self.accounting.post_transaction(
            actor,
            tx_date=tx_date,
            tx_type="expense",
            account="cash",
            amount_paise=amount_paise,
            cash_delta_paise=-amount_paise,
            bank_delta_paise=0,
            description=description or f"Cash Voucher #{voucher_id}",
            source_type="voucher_cash",
            source_id=voucher_id,
            session=session,
        )

    def cancel_cash_voucher(
        self, actor: AuthenticatedUser, *, voucher_id: int, reason: str, session=None
    ) -> AccountingTransactionRecord | None:
        def _find(sess):
            return sess.execute(
                text(
                    "SELECT id FROM accounting_transactions "
                    "WHERE (source_type = 'voucher_cash' OR source_type LIKE 'voucher_cash_rev_%') "
                    "  AND source_id = :vid AND is_reversed = 0;"
                ),
                {"vid": voucher_id},
            ).fetchone()

        if session is not None:
            row = _find(session)
        else:
            with self.db.session_scope() as sess:
                row = _find(sess)
        if row is None:
            return None
        return self.accounting.reverse_transaction(actor, int(row[0]), reason=reason, session=session)

    def repost_cash_voucher_on_edit(
        self,
        actor: AuthenticatedUser,
        *,
        voucher_id: int,
        tx_date: str,
        amount_paise: int,
        cheque_id: int | None = None,
        description: str = "",
        session=None,
    ) -> AccountingTransactionRecord | None:
        rev = self.cancel_cash_voucher(actor, voucher_id=voucher_id, reason="Voucher edited", session=session)
        if cheque_id is not None:
            return None
        source_type = f"voucher_cash_rev_{rev.id}" if rev is not None else "voucher_cash"
        return self.accounting.post_transaction(
            actor,
            tx_date=tx_date,
            tx_type="expense",
            account="cash",
            amount_paise=amount_paise,
            cash_delta_paise=-amount_paise,
            bank_delta_paise=0,
            description=description or f"Cash Voucher #{voucher_id}",
            source_type=source_type,
            source_id=voucher_id,
            session=session,
        )

    def mark_cheque_cleared(self, actor: AuthenticatedUser, *, cheque_id: int, cleared_date: str) -> None:
        actor.require_permission(PERM_DATA_WRITE)
        with self.db.session_scope() as session:
            session.execute(
                text("UPDATE cheques SET cleared_date = :cd WHERE id = :cid;"),
                {"cd": cleared_date, "cid": cheque_id},
            )

    def set_cheque_signed_bulk(self, actor: AuthenticatedUser, *, cheque_ids: list[int], is_signed: bool) -> int:
        actor.require_permission(PERM_DATA_WRITE)
        if not cheque_ids:
            return 0
        val = 1 if is_signed else 0
        with self.db.session_scope() as session:
            for cid in cheque_ids:
                session.execute(
                    text("UPDATE cheques SET is_signed = :val WHERE id = :cid;"),
                    {"val": val, "cid": cid},
                )
        return len(cheque_ids)
