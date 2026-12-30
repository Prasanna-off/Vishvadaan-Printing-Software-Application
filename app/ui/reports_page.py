"""Phase 8 Reports, Analytics & Exports UI (Excel XLSX + UTF-8-BOM CSV)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QDate
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QFileDialog,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import PERM_DATA_READ, AuthenticatedUser
from app.domain.amount_words import format_paise_indian
from app.services.report_service import (
    REPORT_TYPES,
    ReportFilters,
    ReportResult,
    ReportService,
)


def _card(title: str, value: str, sub: str = "") -> tuple[QFrame, QLabel, QLabel]:
    frame = QFrame()
    frame.setProperty("class", "card")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(12, 10, 12, 10)
    layout.setSpacing(2)
    t = QLabel(title.upper())
    t.setProperty("class", "cardTitle")
    v = QLabel(value)
    v.setProperty("class", "cardValue")
    s = QLabel(sub)
    s.setProperty("class", "muted")
    layout.addWidget(t)
    layout.addWidget(v)
    layout.addWidget(s)
    return frame, v, s


class ReportsPage(QWidget):
    """Live financial analytics, 10 filterable reports, and XLSX / CSV export."""

    def __init__(
        self,
        *,
        report_service: ReportService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        self.report_service = report_service
        self._get_current_user = get_current_user
        self._last_result: ReportResult | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        # Live Analytics Cards
        grid = QGridLayout()
        grid.setSpacing(8)
        c1, self.a_don_amt, self.a_don_cnt = _card("Active Donations", "₹0.00", "0 active | 0 voided")
        c2, self.a_cp_amt, self.a_cp_cnt = _card("Cash Vouchers (CP)", "₹0.00", "0 vouchers")
        c3, self.a_bp_amt, self.a_bp_cnt = _card("Bank Vouchers (BP)", "₹0.00", "0 vouchers")
        c4, self.a_chq_cnt, self.a_leaves = _card("Cheques & Books", "0 Active", "0 leaves left")
        grid.addWidget(c1, 0, 0)
        grid.addWidget(c2, 0, 1)
        grid.addWidget(c3, 0, 2)
        grid.addWidget(c4, 0, 3)
        root.addLayout(grid)

        # Report selector + Filters
        fcard = QFrame()
        fcard.setProperty("class", "card")
        fl = QGridLayout(fcard)
        fl.setContentsMargins(12, 10, 12, 10)
        fl.setSpacing(6)

        self.report_combo = QComboBox()
        for code, lbl in REPORT_TYPES:
            self.report_combo.addItem(lbl, code)
        fl.addWidget(QLabel("Report:"), 0, 0)
        fl.addWidget(self.report_combo, 0, 1, 1, 3)

        self.use_dates_check = QCheckBox("Date Range")
        self.from_date = QDateEdit(QDate(QDate.currentDate().year(), 4, 1))
        self.from_date.setCalendarPopup(True)
        self.from_date.setDisplayFormat("dd-MM-yyyy")
        self.to_date = QDateEdit(QDate.currentDate())
        self.to_date.setCalendarPopup(True)
        self.to_date.setDisplayFormat("dd-MM-yyyy")
        fl.addWidget(self.use_dates_check, 0, 4)
        fl.addWidget(self.from_date, 0, 5)
        fl.addWidget(self.to_date, 0, 6)

        self.fy_input = QLineEdit()
        self.fy_input.setPlaceholderText("FY e.g. 2026-27")
        fl.addWidget(QLabel("FY:"), 1, 0)
        fl.addWidget(self.fy_input, 1, 1)

        self.mode_combo = QComboBox()
        self.mode_combo.addItem("All Modes", None)
        for m in ("cash", "upi", "cheque", "neft", "imps", "bank_transfer", "other"):
            self.mode_combo.addItem(m.replace("_", " ").title(), m)
        fl.addWidget(QLabel("Mode:"), 1, 2)
        fl.addWidget(self.mode_combo, 1, 3)

        self.donor_input = QLineEdit()
        self.donor_input.setPlaceholderText("Donor / Bank filter")
        fl.addWidget(QLabel("Search:"), 1, 4)
        fl.addWidget(self.donor_input, 1, 5, 1, 2)

        run_btn = QPushButton("Generate Report")
        run_btn.setProperty("class", "primaryBtn")
        run_btn.clicked.connect(self._run_selected_report)
        exp_xlsx_btn = QPushButton("Export Excel (.xlsx)")
        exp_xlsx_btn.setProperty("class", "secondaryBtn")
        exp_xlsx_btn.clicked.connect(self._export_excel)
        exp_csv_btn = QPushButton("Export CSV (UTF-8)")
        exp_csv_btn.setProperty("class", "secondaryBtn")
        exp_csv_btn.clicked.connect(self._export_csv)
        exp_pdf_btn = QPushButton("Export PDF")
        exp_pdf_btn.setProperty("class", "secondaryBtn")
        exp_pdf_btn.clicked.connect(self._export_pdf)

        btn_row = QHBoxLayout()
        btn_row.addWidget(run_btn)
        btn_row.addStretch()
        btn_row.addWidget(exp_xlsx_btn)
        btn_row.addWidget(exp_csv_btn)
        btn_row.addWidget(exp_pdf_btn)
        fl.addLayout(btn_row, 2, 0, 1, 7)
        root.addWidget(fcard)

        self.summary_label = QLabel("Select a report and click 'Generate Report'.")
        self.summary_label.setProperty("class", "infoBanner")
        root.addWidget(self.summary_label)

        self.table = QTableWidget(0, 0)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.table, 1)

    def refresh_all(self) -> None:
        user = self._get_current_user()
        if user is None or not user.has_permission(PERM_DATA_READ):
            return
        snap = self.report_service.get_analytics(user)
        self.a_don_amt.setText(format_paise_indian(snap.total_donations_paise))
        self.a_don_cnt.setText(f"{snap.total_donations_count} active | {snap.voided_donations_count} voided")
        self.a_cp_amt.setText(format_paise_indian(snap.total_cp_paise))
        self.a_cp_cnt.setText(f"{snap.total_cp_count} vouchers")
        self.a_bp_amt.setText(format_paise_indian(snap.total_bp_paise))
        self.a_bp_cnt.setText(f"{snap.total_bp_count} vouchers ({snap.cancelled_vouchers_count} cancelled)")
        self.a_chq_cnt.setText(f"{snap.total_cheques_count} Active")
        self.a_leaves.setText(
            f"{snap.remaining_leaves_total} leaves left | {snap.cancelled_cheques_count} cancelled"
        )

    def _build_filters(self) -> ReportFilters:
        dfrom = self.from_date.date().toString("yyyy-MM-dd") if self.use_dates_check.isChecked() else None
        dto = self.to_date.date().toString("yyyy-MM-dd") if self.use_dates_check.isChecked() else None
        q = self.donor_input.text().strip() or None
        return ReportFilters(
            date_from=dfrom,
            date_to=dto,
            financial_year=self.fy_input.text().strip() or None,
            payment_mode=self.mode_combo.currentData(),
            donor_query=q,
            bank_name=q,
        )

    def _run_selected_report(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        key = str(self.report_combo.currentData())
        result = self.report_service.run_report(user, key, self._build_filters())
        self._last_result = result

        self.table.setColumnCount(len(result.columns))
        self.table.setHorizontalHeaderLabels(result.columns)
        self.table.setRowCount(len(result.rows))
        for r_idx, row in enumerate(result.rows):
            for c_idx, val in enumerate(row):
                self.table.setItem(r_idx, c_idx, QTableWidgetItem(str(val)))

        total_txt = (
            f"  |  Total: {format_paise_indian(result.total_amount_paise)}"
            if result.total_amount_paise is not None
            else ""
        )
        note_txt = f"  |  {result.notes}" if result.notes else ""
        self.summary_label.setText(f"{result.title} — {result.record_count} row(s){total_txt}{note_txt}")

    def _export_excel(self) -> None:
        user = self._get_current_user()
        if user is None or self._last_result is None:
            QMessageBox.information(self, "Generate First", "Generate a report before exporting.")
            return
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save Excel Report", f"{self._last_result.report_key}.xlsx", "Excel Files (*.xlsx)"
        )
        if not dest:
            return
        self.report_service.export_to_excel(user, self._last_result, Path(dest))
        QMessageBox.information(self, "Exported", f"Excel report saved to:\n{dest}")

    def _export_csv(self) -> None:
        user = self._get_current_user()
        if user is None or self._last_result is None:
            QMessageBox.information(self, "Generate First", "Generate a report before exporting.")
            return
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save CSV Report", f"{self._last_result.report_key}.csv", "CSV Files (*.csv)"
        )
        if not dest:
            return
        self.report_service.export_to_csv(user, self._last_result, Path(dest))
        QMessageBox.information(self, "Exported", f"UTF-8 CSV report saved to:\n{dest}")

    def _export_pdf(self) -> None:
        user = self._get_current_user()
        if user is None or self._last_result is None:
            QMessageBox.information(self, "Generate First", "Generate a report before exporting.")
            return
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save PDF Report", f"{self._last_result.report_key}.pdf", "PDF Files (*.pdf)"
        )
        if not dest:
            return
        self.report_service.export_to_pdf(
            user, self._last_result, Path(dest), filters=self._build_filters()
        )
        QMessageBox.information(self, "Exported", f"PDF report saved to:\n{dest}")
