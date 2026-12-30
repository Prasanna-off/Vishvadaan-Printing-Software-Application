"""Live operational Dashboard using actual SQLite records (Phase 8.1)."""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import text
from datetime import date

from PySide6.QtWidgets import (
    QAbstractItemView,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import PERM_DATA_READ, AuthenticatedUser
from app.domain.amount_words import format_paise_indian
from app.services.cheque_service import ChequeService
from app.services.donation_service import DonationService
from app.services.report_service import ReportFilters, ReportService
from app.services.voucher_service import VoucherService, compute_financial_year
from app.ui.theme import load_logo_pixmap


def _dash_card(title: str, value: str, sub: str = "") -> tuple[QFrame, QLabel, QLabel]:
    card = QFrame()
    card.setProperty("class", "card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(4)
    t = QLabel(title.upper())
    t.setProperty("class", "cardTitle")
    v = QLabel(value)
    v.setProperty("class", "cardValue")
    s = QLabel(sub)
    s.setProperty("class", "muted")
    s.setWordWrap(True)
    layout.addWidget(t)
    layout.addWidget(v)
    layout.addWidget(s)
    return card, v, s


class DashboardPage(QScrollArea):
    """Live office dashboard backed by real SQLite data (no mock figures)."""

    def __init__(
        self,
        *,
        report_service: ReportService,
        donation_service: DonationService,
        cheque_service: ChequeService,
        voucher_service: VoucherService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        accounting_service=None,
        on_navigate: Callable[[str], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)
        self.report_service = report_service
        self.donation_service = donation_service
        self.cheque_service = cheque_service
        self.voucher_service = voucher_service
        self.accounting_service = accounting_service
        self._get_current_user = get_current_user
        self._on_navigate = on_navigate

        container = QWidget()
        container.setObjectName("ContentArea")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(20, 16, 20, 16)
        layout.setSpacing(14)

        top = QHBoxLayout()
        d_logo = QLabel()
        d_logo.setStyleSheet("background: transparent;")
        d_pm = load_logo_pixmap(32)
        if not d_pm.isNull():
            d_logo.setPixmap(d_pm)
        top.addWidget(d_logo)
        today_iso = date.today().isoformat()
        self._current_fy = compute_financial_year(today_iso)
        self.header_lbl = QLabel(f"Vishvadaan Office Dashboard  •  FY {self._current_fy}")
        self.header_lbl.setProperty("class", "heading")
        top.addWidget(self.header_lbl)
        top.addStretch()
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setProperty("class", "secondaryBtn")
        refresh_btn.clicked.connect(self.refresh_all)
        top.addWidget(refresh_btn)
        layout.addLayout(top)

        self.warnings_banner = QLabel("")
        self.warnings_banner.setProperty("class", "errorBanner")
        self.warnings_banner.setWordWrap(True)
        self.warnings_banner.hide()
        layout.addWidget(self.warnings_banner)

        grid = QGridLayout()
        grid.setSpacing(10)
        
        c2, self.d_fy_amt, self.d_fy_sub = _dash_card(f"Donations FY {self._current_fy}", "₹0.00", "0 records")
        c3, self.v_cp_amt, self.v_cp_sub = _dash_card("Cash Vouchers (CP)", "₹0.00", "0 vouchers")
        c4, self.v_bp_amt, self.v_bp_sub = _dash_card("Bank Vouchers (BP)", "₹0.00", "0 vouchers")
        c5, self.c_status_val, self.c_status_sub = _dash_card("Cheques", "0 Issued", "0 pending | 0 cancelled")
        c6, self.b_leaves_val, self.b_leaves_sub = _dash_card("Cheque Books", "0 Active", "0 leaves remaining")
        c7, self.cash_bal_val, self.cash_bal_sub = _dash_card("Cash Balance (FY)", "₹0.00", "Ledger cash")
        c8, self.bank_bal_val, self.bank_bal_sub = _dash_card("Bank Balance (FY)", "₹0.00", "Ledger bank")
        c9, self.assist_val, self.assist_sub = _dash_card("Educational Assistance", "₹0.00", "0 tx | Books & Reimb")
        grid.addWidget(c2, 0, 0)
        grid.addWidget(c3, 0, 1)
        grid.addWidget(c4, 0, 2)
        grid.addWidget(c5, 1, 0)
        grid.addWidget(c6, 1, 1)
        grid.addWidget(c7, 1, 2)
        grid.addWidget(c8, 2, 0)
        grid.addWidget(c9, 2, 1)
        layout.addLayout(grid)

        # Quick navigation buttons
        if on_navigate is not None:
            qrow = QHBoxLayout()
            for key, lbl in (
                ("donations", "Open Donations"),
                ("cheques", "Open Cheques"),
                ("vouchers", "Open Vouchers"),
                ("reports", "Open Reports"),
                ("excel_export", "Export for Excel"),
            ):
                b = QPushButton(lbl)
                b.setProperty("class", "secondaryBtn")
                b.clicked.connect(lambda _c=False, k=key: on_navigate(k))
                qrow.addWidget(b)
            qrow.addStretch()
            layout.addLayout(qrow)

        # Recent Tables
        rec_grid = QGridLayout()
        rec_grid.setSpacing(10)

        self.recent_don_table = self._make_table(["Date", "Donor", "Amount", "Mode"])
        self.recent_chq_table = self._make_table(["Cheque No", "Payee", "Amount", "Status"])
        self.recent_vch_table = self._make_table(["Voucher No", "Payee", "Amount", "Cat"])

        rec_grid.addWidget(self._wrap_table("RECENT DONATIONS", self.recent_don_table), 0, 0)
        rec_grid.addWidget(self._wrap_table("RECENT CHEQUES", self.recent_chq_table), 0, 1)
        rec_grid.addWidget(self._wrap_table("RECENT VOUCHERS", self.recent_vch_table), 0, 2)
        layout.addLayout(rec_grid, 1)

        self.setWidget(container)

    @staticmethod
    def _make_table(headers: list[str]) -> QTableWidget:
        t = QTableWidget(0, len(headers))
        t.setHorizontalHeaderLabels(headers)
        t.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        t.setAlternatingRowColors(True)
        t.horizontalHeader().setStretchLastSection(True)
        t.setMinimumHeight(180)
        return t

    @staticmethod
    def _wrap_table(title: str, table: QTableWidget) -> QFrame:
        box = QFrame()
        box.setProperty("class", "card")
        l = QVBoxLayout(box)
        l.setContentsMargins(10, 10, 10, 10)
        lbl = QLabel(title)
        lbl.setProperty("class", "cardTitle")
        l.addWidget(lbl)
        l.addWidget(table)
        return box

    def set_financial_year(self, fy_label: str) -> None:
        if fy_label:
            self._current_fy = fy_label
            self.header_lbl.setText(f"Vishvadaan Office Dashboard  •  FY {self._current_fy}")
            self.refresh_all()

    def refresh_all(self) -> None:
        user = self._get_current_user()
        if user is None or not user.has_permission(PERM_DATA_READ):
            return

        snap = self.report_service.get_analytics(user)
        fy_don = self.report_service.run_report(
            user, "donation_register", ReportFilters(financial_year=self._current_fy)
        )
        chq_stats = self.cheque_service.get_dashboard_stats(user)
        books = self.cheque_service.list_cheque_books(user)
        active_books = [b for b in books if b.is_active]

        pending_chq = chq_stats.draft_count + chq_stats.ready_count
        issued_cnt = chq_stats.issued_count + chq_stats.cleared_count
        self.d_fy_amt.setText(format_paise_indian(fy_don.total_amount_paise or 0))
        self.d_fy_sub.setText(f"{fy_don.record_count} active in FY {self._current_fy}")
        self.v_cp_amt.setText(format_paise_indian(snap.total_cp_paise))
        self.v_cp_sub.setText(f"{snap.total_cp_count} active vouchers")
        self.v_bp_amt.setText(format_paise_indian(snap.total_bp_paise))
        self.v_bp_sub.setText(f"{snap.total_bp_count} active ({snap.cancelled_vouchers_count} cancelled)")
        self.c_status_val.setText(f"{issued_cnt} Issued")
        self.c_status_sub.setText(f"{pending_chq} pending | {chq_stats.cancelled_count} cancelled")
        self.b_leaves_val.setText(f"{len(active_books)} Active Book(s)")
        avail_leaves = sum(b.remaining_leaves for b in active_books)
        self.b_leaves_sub.setText(f"{avail_leaves} leaves remaining")

        if self.accounting_service is not None:
            bal = self.accounting_service.get_balances(self._current_fy)
            self.cash_bal_val.setText(format_paise_indian(bal.closing_cash_paise))
            self.cash_bal_sub.setText(f"Open: {format_paise_indian(bal.opening_cash_paise)}")
            self.bank_bal_val.setText(format_paise_indian(bal.closing_bank_paise))
            self.bank_bal_sub.setText(f"Open: {format_paise_indian(bal.opening_bank_paise)}")

        assist_rep = self.report_service.run_report(
            user, "educational_assistance_summary", ReportFilters(financial_year=self._current_fy)
        )
        self.assist_val.setText(format_paise_indian(assist_rep.total_amount_paise or 0))
        self.assist_sub.setText(f"{sum(int(r[1]) for r in assist_rep.rows)} assistance tx in FY {self._current_fy}")

        warnings: list[str] = []
        if chq_stats.low_leaf_books:
            warnings.append(
                "Low cheque leaves: "
                + ", ".join(f"{b.bank_name} ({b.remaining_leaves} left)" for b in chq_stats.low_leaf_books)
            )
        if warnings:
            self.warnings_banner.setText("  |  ".join(warnings))
            self.warnings_banner.show()
        else:
            self.warnings_banner.hide()

        recent_d = self.donation_service.search_donations(user, limit=6)
        self.recent_don_table.setRowCount(len(recent_d))
        for i, d in enumerate(recent_d):
            self.recent_don_table.setItem(i, 0, QTableWidgetItem(d.donation_date))
            self.recent_don_table.setItem(i, 1, QTableWidgetItem(d.donor_name))
            self.recent_don_table.setItem(i, 2, QTableWidgetItem(d.amount_display))
            self.recent_don_table.setItem(i, 3, QTableWidgetItem(d.payment_method_display))

        recent_c = self.cheque_service.search_cheques(user, limit=6)
        self.recent_chq_table.setRowCount(len(recent_c))
        for i, c in enumerate(recent_c):
            self.recent_chq_table.setItem(i, 0, QTableWidgetItem(c.cheque_number))
            self.recent_chq_table.setItem(i, 1, QTableWidgetItem(c.payee_name))
            self.recent_chq_table.setItem(i, 2, QTableWidgetItem(c.amount_display))
            self.recent_chq_table.setItem(i, 3, QTableWidgetItem(c.lifecycle_status.title()))

        recent_v = self.voucher_service.search_vouchers(user, limit=6)
        self.recent_vch_table.setRowCount(len(recent_v))
        for i, v in enumerate(recent_v):
            self.recent_vch_table.setItem(i, 0, QTableWidgetItem(v.voucher_number))
            self.recent_vch_table.setItem(i, 1, QTableWidgetItem(v.payee_or_source))
            self.recent_vch_table.setItem(i, 2, QTableWidgetItem(v.amount_display))
            self.recent_vch_table.setItem(i, 3, QTableWidgetItem(v.category))