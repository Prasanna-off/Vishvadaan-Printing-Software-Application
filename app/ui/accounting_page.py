"""Phase 12.3: Cash Book, Bank Book, Contra, FD Transactions & FY/Classification UI."""

from __future__ import annotations

from collections.abc import Callable
from datetime import date
from decimal import Decimal, InvalidOperation

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import AuthenticatedUser, PermissionDeniedError
from app.domain.amount_words import format_paise_indian
from app.services.accounting_service import AccountingError, AccountingService


def _parse_rupees_to_paise(raw: str) -> int:
    txt = (raw or "").strip().replace(",", "")
    if not txt:
        raise AccountingError("Amount is required.")
    try:
        dec = Decimal(txt)
    except InvalidOperation as exc:
        raise AccountingError(f"Invalid amount '{raw}'.") from exc
    if dec <= 0:
        raise AccountingError("Amount must be greater than zero.")
    return int((dec * 100).quantize(Decimal("1")))


class AccountingBooksPage(QWidget):
    """Cash Book, Bank Book, Contra, FD Transactions, and FY & Classifications."""

    def __init__(
        self,
        *,
        accounting_service: AccountingService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        get_selected_fy: Callable[[], str] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.accounting_service = accounting_service
        self._get_current_user = get_current_user
        self._get_selected_fy = get_selected_fy or (lambda: "2026-27")

        root = QVBoxLayout(self)
        root.setContentsMargins(18, 18, 18, 18)
        root.setSpacing(12)

        hdr = QLabel("Accounting & Books (Cash, Bank, Contra, FD & FY)")
        hdr.setProperty("class", "sectionTitle")
        root.addWidget(hdr)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_cash_tab(), "Cash Book")
        self.tabs.addTab(self._build_bank_tab(), "Bank Book")
        self.tabs.addTab(self._build_contra_tab(), "Contra")
        self.tabs.addTab(self._build_fd_tab(), "FD Transactions")
        self.tabs.addTab(self._build_fy_class_tab(), "FY & Classifications")
        root.addWidget(self.tabs, 1)

    # ------------------------------------------------------------------
    # Tab 1: Cash Book
    # ------------------------------------------------------------------
    def _build_cash_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.cash_summary = QLabel("Opening: ₹0.00 | Closing: ₹0.00")
        self.cash_summary.setProperty("class", "sectionTitle")
        layout.addWidget(self.cash_summary)

        form_row = QHBoxLayout()
        self.cash_date = QLineEdit(date.today().isoformat())
        self.cash_date.setPlaceholderText("YYYY-MM-DD")
        self.cash_kind = QComboBox()
        self.cash_kind.addItem("Misc Cash Income (+)", "income")
        self.cash_kind.addItem("Cash Payment (-)", "expense")
        self.cash_amt = QLineEdit()
        self.cash_amt.setPlaceholderText("Amount (₹)")
        self.cash_desc = QLineEdit()
        self.cash_desc.setPlaceholderText("Description / Reference")
        add_btn = QPushButton("Post Cash Entry")
        add_btn.setProperty("class", "primaryBtn")
        add_btn.clicked.connect(self._post_cash_entry)
        for widget in (QLabel("Date:"), self.cash_date, self.cash_kind, self.cash_amt, self.cash_desc, add_btn):
            form_row.addWidget(widget)
        layout.addLayout(form_row)

        flt = QHBoxLayout()
        self.cash_search = QLineEdit()
        self.cash_search.setPlaceholderText("Search cash entries...")
        self.cash_search.returnPressed.connect(self.refresh_all)
        rev_btn = QPushButton("Reverse Selected")
        rev_btn.setProperty("class", "secondaryBtn")
        rev_btn.clicked.connect(lambda: self._reverse_selected(self.cash_table))
        flt.addWidget(self.cash_search, 1)
        flt.addWidget(rev_btn)
        layout.addLayout(flt)

        self.cash_table = QTableWidget(0, 7)
        self.cash_table.setHorizontalHeaderLabels(["ID", "Date", "Type", "Description", "Receipt (+)", "Payment (-)", "Balance"])
        self.cash_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cash_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cash_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.cash_table, 1)
        return w

    # ------------------------------------------------------------------
    # Tab 2: Bank Book
    # ------------------------------------------------------------------
    def _build_bank_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        self.bank_summary = QLabel("Opening: ₹0.00 | Closing: ₹0.00")
        self.bank_summary.setProperty("class", "sectionTitle")
        layout.addWidget(self.bank_summary)

        form_row = QHBoxLayout()
        self.bank_date = QLineEdit(date.today().isoformat())
        self.bank_kind = QComboBox()
        self.bank_kind.addItem("Bank Interest / Misc Credit (+)", "income")
        self.bank_kind.addItem("Bank / SMS / Cheque Charges (-)", "expense")
        self.bank_amt = QLineEdit()
        self.bank_amt.setPlaceholderText("Amount (₹)")
        self.bank_desc = QLineEdit()
        self.bank_desc.setPlaceholderText("Description / Reference")
        add_btn = QPushButton("Post Bank Entry")
        add_btn.setProperty("class", "primaryBtn")
        add_btn.clicked.connect(self._post_bank_entry)
        for widget in (QLabel("Date:"), self.bank_date, self.bank_kind, self.bank_amt, self.bank_desc, add_btn):
            form_row.addWidget(widget)
        layout.addLayout(form_row)

        flt = QHBoxLayout()
        self.bank_search = QLineEdit()
        self.bank_search.setPlaceholderText("Search bank entries...")
        self.bank_search.returnPressed.connect(self.refresh_all)
        rev_btn = QPushButton("Reverse Selected")
        rev_btn.setProperty("class", "secondaryBtn")
        rev_btn.clicked.connect(lambda: self._reverse_selected(self.bank_table))
        flt.addWidget(self.bank_search, 1)
        flt.addWidget(rev_btn)
        layout.addLayout(flt)

        self.bank_table = QTableWidget(0, 7)
        self.bank_table.setHorizontalHeaderLabels(["ID", "Date", "Type", "Description", "Credit (+)", "Debit (-)", "Balance"])
        self.bank_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.bank_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.bank_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.bank_table, 1)
        return w

    # ------------------------------------------------------------------
    # Tab 3: Contra
    # ------------------------------------------------------------------
    def _build_contra_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        form_row = QHBoxLayout()
        self.contra_date = QLineEdit(date.today().isoformat())
        self.contra_dir = QComboBox()
        self.contra_dir.addItem("Self-Cheque Withdrawal (Bank → Cash)", "withdraw")
        self.contra_dir.addItem("Cash Deposit (Cash → Bank)", "deposit")
        self.contra_amt = QLineEdit()
        self.contra_amt.setPlaceholderText("Amount (₹)")
        self.contra_ref = QLineEdit()
        self.contra_ref.setPlaceholderText("Cheque / Ref No")
        self.contra_desc = QLineEdit()
        self.contra_desc.setPlaceholderText("Description")
        add_btn = QPushButton("Post Contra")
        add_btn.setProperty("class", "primaryBtn")
        add_btn.clicked.connect(self._post_contra)
        rev_btn = QPushButton("Reverse Selected")
        rev_btn.setProperty("class", "secondaryBtn")
        rev_btn.clicked.connect(lambda: self._reverse_selected(self.contra_table))
        scan_btn = QPushButton("Scan & Correct Anomalies")
        scan_btn.setProperty("class", "secondaryBtn")
        scan_btn.clicked.connect(self._scan_and_correct_contra)
        for widget in (self.contra_date, self.contra_dir, self.contra_amt, self.contra_ref, self.contra_desc, add_btn, rev_btn, scan_btn):
            form_row.addWidget(widget)
        layout.addLayout(form_row)

        self.contra_table = QTableWidget(0, 6)
        self.contra_table.setHorizontalHeaderLabels(["ID", "Date", "Direction", "Amount", "Cash Delta", "Bank Delta"])
        self.contra_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.contra_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.contra_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.contra_table, 1)
        return w

    # ------------------------------------------------------------------
    # Tab 4: FD Transactions
    # ------------------------------------------------------------------
    def _build_fd_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        form_row = QHBoxLayout()
        self.fd_date = QLineEdit(date.today().isoformat())
        self.fd_kind = QComboBox()
        self.fd_kind.addItem("FD Creation (Bank Outflow)", "create")
        self.fd_kind.addItem("FD Maturity (Principal → Bank)", "mature")
        self.fd_kind.addItem("FD Interest (Income → Bank)", "interest")
        self.fd_amt = QLineEdit()
        self.fd_amt.setPlaceholderText("Amount (₹)")
        self.fd_ref = QLineEdit()
        self.fd_ref.setPlaceholderText("FD Reference / Receipt No")
        add_btn = QPushButton("Post FD Entry")
        add_btn.setProperty("class", "primaryBtn")
        add_btn.clicked.connect(self._post_fd)
        rev_btn = QPushButton("Reverse Selected")
        rev_btn.setProperty("class", "secondaryBtn")
        rev_btn.clicked.connect(lambda: self._reverse_selected(self.fd_table))
        for widget in (self.fd_date, self.fd_kind, self.fd_amt, self.fd_ref, add_btn, rev_btn):
            form_row.addWidget(widget)
        layout.addLayout(form_row)

        self.fd_table = QTableWidget(0, 5)
        self.fd_table.setHorizontalHeaderLabels(["ID", "Date", "Type", "Description", "Bank Delta"])
        self.fd_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.fd_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.fd_table.horizontalHeader().setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.fd_table, 1)
        return w

    # ------------------------------------------------------------------
    # Tab 5: FY & Classifications
    # ------------------------------------------------------------------
    def _build_fy_class_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(10)

        fy_box = QFrame()
        fy_form = QFormLayout(fy_box)
        self.fy_label_input = QLineEdit("2026-27")
        self.fy_open_cash = QLineEdit("0.00")
        self.fy_open_bank = QLineEdit("0.00")
        fy_btns = QHBoxLayout()
        save_ob_btn = QPushButton("Save Opening Balances")
        save_ob_btn.clicked.connect(self._save_fy_opening)
        close_fy_btn = QPushButton("Close Financial Year & Create Next FY")
        close_fy_btn.clicked.connect(self._close_fy)
        reopen_fy_btn = QPushButton("Reopen Locked FY")
        reopen_fy_btn.clicked.connect(self._reopen_fy)
        seed_cls_btn = QPushButton("Seed Default Classifications")
        seed_cls_btn.clicked.connect(self._seed_classifications)
        for b in (save_ob_btn, close_fy_btn, reopen_fy_btn, seed_cls_btn):
            fy_btns.addWidget(b)
        fy_form.addRow("Financial Year:", self.fy_label_input)
        fy_form.addRow("Opening Cash (₹):", self.fy_open_cash)
        fy_form.addRow("Opening Bank (₹):", self.fy_open_bank)
        fy_form.addRow(fy_btns)
        layout.addWidget(fy_box)

        self.fy_table = QTableWidget(0, 5)
        self.fy_table.setHorizontalHeaderLabels(["FY", "Start", "End", "Opening Cash", "Opening Bank / Locked"])
        self.fy_table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        layout.addWidget(self.fy_table, 1)
        return w

    # ------------------------------------------------------------------
    # Actions
    # ------------------------------------------------------------------
    def _post_cash_entry(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            amt = _parse_rupees_to_paise(self.cash_amt.text())
            kind = str(self.cash_kind.currentData())
            delta = amt if kind == "income" else -amt
            self.accounting_service.post_transaction(
                user,
                tx_date=self.cash_date.text().strip(),
                tx_type=kind,
                account="cash",
                amount_paise=amt,
                cash_delta_paise=delta,
                bank_delta_paise=0,
                description=self.cash_desc.text().strip(),
            )
            self.cash_amt.clear()
            self.cash_desc.clear()
            self.refresh_all()
        except (PermissionDeniedError, AccountingError, ValueError) as exc:
            QMessageBox.warning(self, "Cash Entry Error", str(exc))

    def _post_bank_entry(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            amt = _parse_rupees_to_paise(self.bank_amt.text())
            kind = str(self.bank_kind.currentData())
            delta = amt if kind == "income" else -amt
            self.accounting_service.post_transaction(
                user,
                tx_date=self.bank_date.text().strip(),
                tx_type=kind,
                account="bank",
                amount_paise=amt,
                cash_delta_paise=0,
                bank_delta_paise=delta,
                description=self.bank_desc.text().strip(),
            )
            self.bank_amt.clear()
            self.bank_desc.clear()
            self.refresh_all()
        except (PermissionDeniedError, AccountingError, ValueError) as exc:
            QMessageBox.warning(self, "Bank Entry Error", str(exc))

    def _post_contra(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            amt = _parse_rupees_to_paise(self.contra_amt.text())
            direction = str(self.contra_dir.currentData())
            cd, bd = (amt, -amt) if direction == "withdraw" else (-amt, amt)
            ref = self.contra_ref.text().strip()
            desc = self.contra_desc.text().strip()
            full_desc = f"[{ref}] {desc}".strip() if ref else desc
            self.accounting_service.post_transaction(
                user,
                tx_date=self.contra_date.text().strip(),
                tx_type="contra",
                account="both",
                amount_paise=amt,
                cash_delta_paise=cd,
                bank_delta_paise=bd,
                description=full_desc or direction,
            )
            self.contra_amt.clear()
            self.contra_ref.clear()
            self.contra_desc.clear()
            self.refresh_all()
        except (PermissionDeniedError, AccountingError, ValueError) as exc:
            QMessageBox.warning(self, "Contra Error", str(exc))

    def _post_fd(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            amt = _parse_rupees_to_paise(self.fd_amt.text())
            kind = str(self.fd_kind.currentData())
            ref = self.fd_ref.text().strip()
            if kind == "create":
                tx_type, bd, desc = "fd_transfer", -amt, f"FD Created {ref}".strip()
            elif kind == "mature":
                tx_type, bd, desc = "fd_transfer", amt, f"FD Matured {ref}".strip()
            else:
                tx_type, bd, desc = "income", amt, f"FD Interest {ref}".strip()
            self.accounting_service.post_transaction(
                user,
                tx_date=self.fd_date.text().strip(),
                tx_type=tx_type,
                account="bank",
                amount_paise=amt,
                cash_delta_paise=0,
                bank_delta_paise=bd,
                description=desc,
            )
            self.fd_amt.clear()
            self.fd_ref.clear()
            self.refresh_all()
        except (PermissionDeniedError, AccountingError, ValueError) as exc:
            QMessageBox.warning(self, "FD Entry Error", str(exc))

    def _reverse_selected(self, table: QTableWidget) -> None:
        user = self._get_current_user()
        if user is None:
            return
        row = table.currentRow()
        if row < 0:
            return
        tx_id = int(table.item(row, 0).text())
        reason, ok = QInputDialog.getText(self, "Reverse Transaction", f"Reason for reversing transaction #{tx_id}:")
        if not ok or not reason.strip():
            return
        try:
            self.accounting_service.reverse_transaction(user, tx_id, reason=reason.strip())
            self.refresh_all()
        except (PermissionDeniedError, AccountingError) as exc:
            QMessageBox.warning(self, "Reversal Failed", str(exc))

    def _save_fy_opening(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            oc = int((Decimal(self.fy_open_cash.text().strip() or "0") * 100).quantize(Decimal("1")))
            ob = int((Decimal(self.fy_open_bank.text().strip() or "0") * 100).quantize(Decimal("1")))
            self.accounting_service.set_opening_balances(
                user, self.fy_label_input.text().strip(), opening_cash_paise=oc, opening_bank_paise=ob
            )
            self.refresh_all()
        except (PermissionDeniedError, AccountingError, InvalidOperation) as exc:
            QMessageBox.warning(self, "FY Error", str(exc))

    def _scan_and_correct_contra(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            anomalies = self.accounting_service.detect_contra_anomalies(user)
            dups = anomalies["duplicate_contras"]
            bps = anomalies["misclassified_bp_vouchers"]
            missing_chqs = self.accounting_service.detect_missing_cheque_postings(user)
            if not dups and not bps and not missing_chqs:
                QMessageBox.information(self, "Accounting Audit", "No duplicate Contras, misclassified BP vouchers, or missing cheque postings found.")
                return
            confirmed_dup_ids: list[int] = []
            for d in dups:
                d_msg = (
                    f"Suspected Duplicate Contra:\n"
                    f"• Transaction ID: {d['tx_id']} (duplicates ID {d['original_tx_id']})\n"
                    f"• Date: {d['tx_date']} | Amount: {_fmt_paise(d['amount_paise'])}\n"
                    f"• Description: {d['description']}\n\n"
                    f"Reverse this duplicate Contra entry?"
                )
                if QMessageBox.question(self, "Confirm Duplicate Contra Reversal", d_msg) == QMessageBox.StandardButton.Yes:
                    confirmed_dup_ids.append(d["tx_id"])

            confirmed_bp_ids: list[int] = []
            if bps:
                bp_msg = (
                    f"Detected {len(bps)} misclassified self-cheque BP voucher(s).\n"
                    f"Reclassify them from BP to CONTRA?"
                )
                if QMessageBox.question(self, "Confirm BP -> CONTRA Reclassification", bp_msg) == QMessageBox.StandardButton.Yes:
                    confirmed_bp_ids = [b["voucher_id"] for b in bps]

            confirmed_chq_ids: list[int] = []
            for mc in missing_chqs:
                c_msg = (
                    f"Issued Cheque Missing Ledger Posting:\n"
                    f"• Cheque No: {mc['cheque_number']} ({mc['cheque_category']})\n"
                    f"• Date: {mc['cheque_date']} | Amount: {_fmt_paise(mc['amount_paise'])}\n"
                    f"• Payee: {mc['payee_name']}\n\n"
                    f"Post missing ledger entry for this issued cheque?"
                )
                if QMessageBox.question(self, "Confirm Missing Cheque Posting", c_msg) == QMessageBox.StandardButton.Yes:
                    confirmed_chq_ids.append(mc["cheque_id"])

            if not confirmed_dup_ids and not confirmed_bp_ids and not confirmed_chq_ids:
                return
            res = self.accounting_service.apply_contra_corrections(
                user,
                duplicate_tx_ids=confirmed_dup_ids,
                misclassified_voucher_ids=confirmed_bp_ids,
            )
            posted_chqs = self.accounting_service.apply_cheque_posting_reconciliation(
                user,
                cheque_ids=confirmed_chq_ids,
            )
            QMessageBox.information(
                self,
                "Correction Applied",
                f"Reversed {res['reversed_contras']} duplicate Contra(s), reclassified {res['reclassified_vouchers']} voucher(s), and posted {posted_chqs} missing cheque(s).",
            )
            self.refresh_all()
        except (PermissionDeniedError, AccountingError) as exc:
            QMessageBox.warning(self, "Contra Audit Error", str(exc))

    def _close_fy(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        fy = self.fy_label_input.text().strip()
        if not fy:
            QMessageBox.warning(self, "Close FY", "Enter a Financial Year label (e.g. 2026-27).")
            return
        try:
            bal = self.accounting_service.get_balances(fy)
            with self.accounting_service.db.session_scope() as session:
                out_chq = int(
                    session.execute(
                        text(
                            "SELECT COUNT(*) FROM cheques "
                            "WHERE COALESCE(lifecycle_status,'draft') IN ('issued','printed','reprinted') "
                            "AND COALESCE(cleared_date, '') = '';"
                        )
                    ).scalar()
                    or 0
                )
                pend_vch = int(
                    session.execute(
                        text("SELECT COUNT(*) FROM vouchers WHERE financial_year = :fy AND status = 'draft';"),
                        {"fy": fy},
                    ).scalar()
                    or 0
                )
            summary = (
                f"Financial Year: {fy}\n"
                f"Closing Cash: {_fmt_paise(bal.closing_cash_paise)}\n"
                f"Closing Bank: {_fmt_paise(bal.closing_bank_paise)}\n"
                f"Outstanding Uncleared Cheques: {out_chq}\n"
                f"Pending Draft Vouchers: {pend_vch}\n\n"
                f"Step 1 of 2: Are you sure you want to close FY {fy} and carry forward balances?"
            )
            if QMessageBox.question(self, "Close Financial Year (1/2)", summary) != QMessageBox.StandardButton.Yes:
                return
            confirm2 = QMessageBox.question(
                self,
                "Close Financial Year (2/2)",
                f"FINAL CONFIRMATION: Closing FY {fy} will lock all records in {fy} as strictly read-only, "
                f"create a verified database backup, and initialize the next Financial Year.\n\nProceed?",
            )
            if confirm2 != QMessageBox.StandardButton.Yes:
                return
            # Create and verify backup before closing
            import shutil, sqlite3
            from pathlib import Path
            db_file = Path(self.accounting_service.db.engine.url.database)
            if db_file.exists():
                bak_dir = db_file.parent / "DB-Backup"
                bak_dir.mkdir(parents=True, exist_ok=True)
                bak_path = bak_dir / f"pre_close_fy_{fy}.db"
                shutil.copy2(db_file, bak_path)
                conn = sqlite3.connect(str(bak_path))
                chk = conn.execute("PRAGMA integrity_check;").fetchone()
                conn.close()
                if not chk or chk[0] != "ok":
                    raise AccountingError("Database backup integrity check failed; FY closing aborted.")
            self.accounting_service.close_financial_year(user, fy, carry_forward=True)
            QMessageBox.information(self, "FY Closed", f"FY {fy} closed and next FY initialized.")
            self.refresh_all()
        except (PermissionDeniedError, AccountingError, OSError) as exc:
            QMessageBox.warning(self, "Close FY Error", str(exc))

    def _reopen_fy(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        reason, ok = QInputDialog.getText(self, "Reopen FY", "Audit reason for reopening:")
        if not ok or not reason.strip():
            return
        try:
            self.accounting_service.reopen_financial_year(user, self.fy_label_input.text().strip(), reason=reason.strip())
            self.refresh_all()
        except (PermissionDeniedError, AccountingError) as exc:
            QMessageBox.warning(self, "Reopen FY Error", str(exc))

    def _seed_classifications(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        try:
            self.accounting_service.seed_default_classifications(user)
            QMessageBox.information(self, "Classifications", "Default accounting heads and type codes seeded.")
        except (PermissionDeniedError, AccountingError) as exc:
            QMessageBox.warning(self, "Error", str(exc))

    # ------------------------------------------------------------------
    # Refresh
    # ------------------------------------------------------------------
    def refresh_all(self) -> None:
        fy = self._get_selected_fy()
        fy_filter = None if fy == "ALL" else fy
        bal = self.accounting_service.get_balances(fy_filter)
        self.cash_summary.setText(
            f"Opening: {format_paise_indian(bal.opening_cash_paise)}  |  Closing: {format_paise_indian(bal.closing_cash_paise)}"
        )
        self.bank_summary.setText(
            f"Opening: {format_paise_indian(bal.opening_bank_paise)}  |  Closing: {format_paise_indian(bal.closing_bank_paise)}"
        )

        # Cash table
        cash_rows = self.accounting_service.list_transactions(
            fy_label=fy_filter, account="cash", query=self.cash_search.text()
        )
        self.cash_table.setRowCount(len(cash_rows))
        running = bal.opening_cash_paise
        for i, r in enumerate(cash_rows):
            running += r.cash_delta_paise
            rec = format_paise_indian(r.cash_delta_paise) if r.cash_delta_paise > 0 else ""
            pay = format_paise_indian(-r.cash_delta_paise) if r.cash_delta_paise < 0 else ""
            for col, val in enumerate([str(r.id), r.tx_date, r.tx_type, r.description, rec, pay, format_paise_indian(running)]):
                self.cash_table.setItem(i, col, QTableWidgetItem(val))

        # Bank table
        bank_rows = self.accounting_service.list_transactions(
            fy_label=fy_filter, account="bank", query=self.bank_search.text()
        )
        self.bank_table.setRowCount(len(bank_rows))
        running_b = bal.opening_bank_paise
        for i, r in enumerate(bank_rows):
            running_b += r.bank_delta_paise
            cr = format_paise_indian(r.bank_delta_paise) if r.bank_delta_paise > 0 else ""
            dr = format_paise_indian(-r.bank_delta_paise) if r.bank_delta_paise < 0 else ""
            for col, val in enumerate([str(r.id), r.tx_date, r.tx_type, r.description, cr, dr, format_paise_indian(running_b)]):
                self.bank_table.setItem(i, col, QTableWidgetItem(val))

        # Contra table
        contra_rows = self.accounting_service.list_transactions(fy_label=fy_filter, tx_type="contra")
        self.contra_table.setRowCount(len(contra_rows))
        for i, r in enumerate(contra_rows):
            for col, val in enumerate([
                str(r.id), r.tx_date, r.description, format_paise_indian(r.amount_paise),
                format_paise_indian(r.cash_delta_paise), format_paise_indian(r.bank_delta_paise)
            ]):
                self.contra_table.setItem(i, col, QTableWidgetItem(val))

        # FD table
        fd_rows = self.accounting_service.list_transactions(fy_label=fy_filter, tx_type="fd_transfer")
        self.fd_table.setRowCount(len(fd_rows))
        for i, r in enumerate(fd_rows):
            for col, val in enumerate([str(r.id), r.tx_date, r.tx_type, r.description, format_paise_indian(r.bank_delta_paise)]):
                self.fd_table.setItem(i, col, QTableWidgetItem(val))

        # FY table
        fys = self.accounting_service.list_financial_years()
        self.fy_table.setRowCount(len(fys))
        for i, f in enumerate(fys):
            status = "LOCKED" if f.is_locked else "Open"
            for col, val in enumerate([
                f.fy_label, f.start_date, f.end_date,
                format_paise_indian(f.opening_cash_paise),
                f"{format_paise_indian(f.opening_bank_paise)} ({status})",
            ]):
                self.fy_table.setItem(i, col, QTableWidgetItem(val))
