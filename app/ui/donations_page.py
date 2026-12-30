"""Phase 5 Donations Module UI: Dashboard, List/Search, CSV Import, Donor Statements & DR Print."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QColor, QImage, QPainter, QPixmap
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import (
    PERM_DATA_READ,
    PERM_DATA_WRITE,
    PERM_DONATIONS_DELETE,
    PERM_PRINT_EXECUTE,
    AuthenticatedUser,
    PermissionDeniedError,
)
from app.domain.amount_words import amount_to_words, format_paise_indian, rupees_to_paise
from app.domain.text_wrap import wrap_payee_name
from app.services.financial_integration_service import BulkResult
from app.ui.preview_viewport import PreviewViewport
from app.ui.bulk_selection import (
    build_bulk_bar,
    confirm_bulk_action,
    get_checked_ids,
    make_checkbox_item,
    show_bulk_summary,
)
from app.infrastructure.printing.physical_renderer import (
    compute_a4_stationery_origin_mm,
    configure_printer_for_a4_landscape,
    render_template_to_painter,
    validate_effective_printer_settings,
)
from app.services.donation_service import (
    DEFAULT_DONATION_PURPOSE,
    IMPORT_TARGET_FIELDS,
    PAYMENT_METHODS,
    CsvPreview,
    DonationError,
    DonationRecord,
    DonationService,
    StagedImportRow,
    build_receipt_field_data,
    guess_column_mapping,
    load_csv_preview,
)
from app.services.print_service import PrintSafetyError, PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.template_service import TemplateService


def _make_stat_card(title: str, value: str, subtitle: str = "") -> tuple[QFrame, QLabel, QLabel]:
    card = QFrame()
    card.setProperty("class", "card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(14, 12, 14, 12)
    layout.setSpacing(4)
    t_lbl = QLabel(title.upper())
    t_lbl.setProperty("class", "cardTitle")
    v_lbl = QLabel(value)
    v_lbl.setProperty("class", "cardValue")
    s_lbl = QLabel(subtitle)
    s_lbl.setProperty("class", "muted")
    layout.addWidget(t_lbl)
    layout.addWidget(v_lbl)
    layout.addWidget(s_lbl)
    return card, v_lbl, s_lbl


class DonationFormDialog(QDialog):
    """Manual Donation entry & editing dialog with live Indian amount-in-words preview."""

    def __init__(
        self,
        *,
        record: DonationRecord | None = None,
        read_only: bool = False,
        donor_service=None,
        actor: AuthenticatedUser | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.record = record
        self.donor_service = donor_service
        self.actor = actor
        self.setWindowTitle(
            "Donation Details" if read_only else ("Edit Donation" if record else "Add Donation Manually")
        )
        self.setModal(True)
        self.setFixedWidth(520)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        donor_row = QHBoxLayout()
        self.donor_combo = QComboBox()
        self.donor_combo.setEditable(True)
        self.donor_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        if donor_service is not None:
            for d in donor_service.list_donors(active_only=True):
                self.donor_combo.addItem(f"{d.name} ({d.donor_serial})" if d.donor_serial else d.name, d.name)
        self.donor_combo.setEditText(record.donor_name if record else "")
        self.donor_combo.editTextChanged.connect(self._update_payee_wrap_preview)
        donor_row.addWidget(self.donor_combo, 1)
        if not read_only and donor_service is not None and actor is not None:
            quick_btn = QPushButton("+ Quick Donor")
            quick_btn.setProperty("class", "secondaryBtn")
            quick_btn.clicked.connect(self._quick_create_donor)
            donor_row.addWidget(quick_btn)
        form.addRow("Donor Name *", donor_row)

        self.payee_wrap_label = QLabel("")
        self.payee_wrap_label.setProperty("class", "muted")
        self.payee_wrap_label.setWordWrap(True)
        form.addRow("Receipt Lines", self.payee_wrap_label)

        self.date_input = QDateEdit()
        self.date_input.setCalendarPopup(True)
        self.date_input.setDisplayFormat("dd-MM-yyyy")
        if record:
            self.date_input.setDate(QDate.fromString(record.donation_date, "yyyy-MM-dd"))
        else:
            self.date_input.setDate(QDate.currentDate())
        form.addRow("Donation Date *", self.date_input)

        self.amount_input = QLineEdit(
            f"{record.amount_paise / 100:.2f}" if record else ""
        )
        self.amount_input.setPlaceholderText("e.g. 10000.00")
        self.amount_input.textChanged.connect(self._update_words_preview)
        form.addRow("Amount (₹) *", self.amount_input)

        self.words_label = QLabel("Rupees Zero Only")
        self.words_label.setProperty("class", "infoBanner")
        self.words_label.setWordWrap(True)
        form.addRow("In Words", self.words_label)

        self.method_combo = QComboBox()
        for code, lbl in PAYMENT_METHODS:
            self.method_combo.addItem(lbl, code)
        if record:
            idx = self.method_combo.findData(record.payment_method)
            if idx >= 0:
                self.method_combo.setCurrentIndex(idx)
        self.method_combo.currentIndexChanged.connect(self._sync_conditional_fields)
        form.addRow("Payment Method *", self.method_combo)

        self.cheque_input = QLineEdit(record.cheque_number if record else "")
        self.cheque_input.setPlaceholderText("Cheque number (for Cheque payments)")
        form.addRow("Cheque Number", self.cheque_input)

        self.ref_input = QLineEdit(record.payment_reference if record else "")
        self.ref_input.setPlaceholderText("UPI / NEFT / IMPS / Bank reference number")
        form.addRow("Bank / UPI Ref No.", self.ref_input)

        self.bank_input = QLineEdit(record.bank_name if record else "")
        self.bank_input.setPlaceholderText("Bank name (optional)")
        form.addRow("Bank Name", self.bank_input)

        self.purpose_input = QLineEdit(record.purpose if record else DEFAULT_DONATION_PURPOSE)
        form.addRow("Purpose *", self.purpose_input)

        self.desc_input = QTextEdit(record.description if record else "")
        self.desc_input.setFixedHeight(58)
        self.desc_input.setPlaceholderText("Optional notes or remarks")
        form.addRow("Description / Notes", self.desc_input)

        layout.addLayout(form)

        if read_only:
            for w in (
                self.donor_combo,
                self.date_input,
                self.amount_input,
                self.method_combo,
                self.cheque_input,
                self.ref_input,
                self.bank_input,
                self.purpose_input,
                self.desc_input,
            ):
                w.setEnabled(False)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Close" if read_only else "Cancel")
        cancel_btn.setProperty("class", "secondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        btn_row.addWidget(cancel_btn)
        if not read_only:
            save_btn = QPushButton("Save Donation")
            save_btn.setProperty("class", "primaryBtn")
            save_btn.clicked.connect(self.accept)
            btn_row.addWidget(save_btn)
        layout.addLayout(btn_row)

        self._update_payee_wrap_preview()
        self._update_words_preview()
        self._sync_conditional_fields()

    def _quick_create_donor(self) -> None:
        if self.donor_service is None or self.actor is None:
            return
        name, ok = QInputDialog.getText(self, "Quick Create Donor", "Donor Name:")
        if not ok or not name.strip():
            return
        rec = self.donor_service.create_donor(self.actor, name=name.strip())
        self.donor_combo.addItem(rec.name, rec.name)
        self.donor_combo.setEditText(rec.name)

    def _update_payee_wrap_preview(self) -> None:
        raw = self.donor_combo.currentText().strip()
        if not raw:
            self.payee_wrap_label.setText("Line 1 (max 33 chars) / Line 2 auto-wrapped at word boundary")
            return
        w = wrap_payee_name(raw)
        if w.fits_two_lines:
            l2 = w.line2 if w.line2 else "(blank)"
            self.payee_wrap_label.setText(f"Line 1: {w.line1}  |  Line 2: {l2}")
        else:
            self.payee_wrap_label.setText(f"WARNING: {w.warning}")

    def _update_words_preview(self) -> None:
        raw = self.amount_input.text().strip()
        if not raw:
            self.words_label.setText("Enter an amount to preview in words")
            return
        try:
            self.words_label.setText(amount_to_words(raw))
        except ValueError:
            self.words_label.setText("Enter a valid positive number")

    def _sync_conditional_fields(self) -> None:
        if not self.method_combo.isEnabled():
            return
        method = str(self.method_combo.currentData())
        self.cheque_input.setEnabled(method == "cheque")
        self.ref_input.setEnabled(method in ("upi", "neft", "imps", "bank_transfer", "other"))
        self.bank_input.setEnabled(method in ("cheque", "neft", "imps", "bank_transfer"))

    def values(self) -> dict[str, object]:
        return {
            "donor_name": (self.donor_combo.currentData() or self.donor_combo.currentText()).strip(),
            "donation_date": self.date_input.date().toString("yyyy-MM-dd"),
            "amount_raw": self.amount_input.text().strip(),
            "payment_method": str(self.method_combo.currentData()),
            "cheque_number": self.cheque_input.text().strip(),
            "payment_reference": self.ref_input.text().strip(),
            "bank_name": self.bank_input.text().strip(),
            "purpose": self.purpose_input.text().strip() or DEFAULT_DONATION_PURPOSE,
            "description": self.desc_input.toPlainText().strip(),
        }


class DonationReceiptPrintDialog(QDialog):
    """Preview & print a Donation Receipt using the exact DR (171 × 130 mm) template."""

    def __init__(
        self,
        *,
        donation: DonationRecord,
        actor: AuthenticatedUser,
        donation_service: DonationService,
        template_service: TemplateService,
        profile_service: PrinterProfileService,
        print_service: PrintService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.donation = donation
        self.actor = actor
        self.donation_service = donation_service
        self.template_service = template_service
        self.profile_service = profile_service
        self.print_service = print_service

        self.setWindowTitle(f"Donation Receipt — {donation.donor_name}")
        self.setModal(True)
        self.resize(820, 620)

        layout = QVBoxLayout(self)
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("DR Template:"))
        self.template_combo = QComboBox()
        templates = self.template_service.list_templates(
            actor, template_type="donation_receipt", include_archived=False
        )
        for t in templates:
            tag = " [ACTIVE]" if t.is_active else ""
            self.template_combo.addItem(f"{t.template_name} v{t.version_number} ({t.status}){tag}", t.id)
        if not templates:
            self.template_combo.addItem("(No Donation Receipt template configured)", None)
        self.template_combo.currentIndexChanged.connect(self._render_preview)
        ctrl.addWidget(self.template_combo, 1)

        ctrl.addWidget(QLabel("Printer:"))
        self.printer_combo = QComboBox()
        profiles = self.profile_service.list_profiles(actor)
        for p in profiles:
            self.printer_combo.addItem(f"{p.profile_name} ({p.printer_name})", p.id)
        if not profiles:
            self.printer_combo.addItem("(No printer profile configured)", None)
        self.printer_combo.currentIndexChanged.connect(self._render_preview)
        ctrl.addWidget(self.printer_combo)

        self.scan_check = QCheckBox("Preview Scan")
        self.scan_check.setChecked(True)
        self.scan_check.toggled.connect(self._render_preview)
        ctrl.addWidget(self.scan_check)
        layout.addLayout(ctrl)

        wrap = wrap_payee_name(donation.donor_name)
        if not wrap.fits_two_lines:
            warn_banner = QLabel(f"WARNING: {wrap.warning}")
            warn_banner.setProperty("class", "errorBanner")
            warn_banner.setWordWrap(True)
            layout.addWidget(warn_banner)

        note = QLabel(
            "Note: Receipt serial number (S.No.) is pre-printed on the booklet and will NOT be printed. "
            "Reference scan is hidden automatically during production printing."
        )
        note.setProperty("class", "infoBanner")
        note.setWordWrap(True)
        layout.addWidget(note)

        self.preview_viewport = PreviewViewport(self)
        layout.addWidget(self.preview_viewport, 1)

        btns = QHBoxLayout()
        close_btn = QPushButton("Close")
        close_btn.setProperty("class", "secondaryBtn")
        close_btn.clicked.connect(self.reject)
        test_btn = QPushButton("Test Print (Plain Paper)")
        test_btn.setProperty("class", "secondaryBtn")
        test_btn.clicked.connect(lambda: self._do_print(mode="test"))
        self.prod_btn = QPushButton(
            "Reprint Receipt" if donation.print_count > 0 else "Production Print Receipt"
        )
        self.prod_btn.setProperty("class", "primaryBtn")
        self.prod_btn.clicked.connect(lambda: self._do_print(mode="production"))
        btns.addWidget(close_btn)
        btns.addStretch()
        btns.addWidget(test_btn)
        btns.addWidget(self.prod_btn)
        layout.addLayout(btns)

        self._render_preview()

    def _render_preview(self) -> None:
        tid = self.template_combo.currentData()
        if tid is None:
            self.preview_viewport.set_message(
                "No Donation Receipt (DR) template exists yet. Create & approve one in Print Designer."
            )
            self.prod_btn.setEnabled(False)
            return
        t = self.template_service.get_template(self.actor, int(tid))
        pid = self.printer_combo.currentData()
        ox, oy = (
            self.profile_service.compute_total_offset(int(pid), "donation_receipt")
            if pid is not None
            else (0.0, 0.0)
        )
        a4_align = self.profile_service.get_a4_alignment(int(pid), "donation_receipt") if pid is not None else None
        canvas_w_mm = 297.0 if (a4_align and a4_align.paper_mode.lower() in ("a4", "letter")) else t.width_mm
        canvas_h_mm = 210.0 if (a4_align and a4_align.paper_mode.lower() in ("a4", "letter")) else t.height_mm
        dpi = 120.0
        img = QImage(
            max(200, int(canvas_w_mm * dpi / 25.4)),
            max(120, int(canvas_h_mm * dpi / 25.4)),
            QImage.Format.Format_ARGB32,
        )
        img.fill(Qt.GlobalColor.white)
        painter = QPainter(img)
        data = build_receipt_field_data(self.donation)
        render_template_to_painter(
            painter,
            t,
            data,
            offset_x_mm=ox,
            offset_y_mm=oy,
            dpi_x=dpi,
            dpi_y=dpi,
            context={"document_category": "DR"},
            include_scan=self.scan_check.isChecked(),
            is_test_print=False,
            use_sample_fallback=False,
            a4_alignment=a4_align,
        )
        painter.end()
        self.preview_viewport.set_pixmap(QPixmap.fromImage(img))
        self.prod_btn.setEnabled(pid is not None)

    def _do_print(self, *, mode: str) -> None:
        tid = self.template_combo.currentData()
        if tid is None:
            QMessageBox.warning(self, "Template Missing", "Select a Donation Receipt template first.")
            return
        t = self.template_service.get_template(self.actor, int(tid))
        pid = self.printer_combo.currentData()
        prof = self.profile_service.get_profile(self.actor, int(pid)) if pid is not None else None
        ox, oy = (
            self.profile_service.compute_total_offset(prof.id, "donation_receipt")
            if prof is not None
            else (0.0, 0.0)
        )

        is_reprint = mode == "production" and self.donation.print_count > 0
        reason = ""
        if mode == "production":
            if prof is None:
                QMessageBox.warning(self, "Printer Required", "Configure and select a printer profile first.")
                return
            if is_reprint:
                reason, ok = QInputDialog.getText(
                    self, "Reprint Reason Required", "Enter reason for reprinting this donation receipt:"
                )
                if not ok:
                    return
            try:
                self.print_service.validate_production_print(
                    self.actor,
                    t,
                    document_category="DR",
                    is_reprint=is_reprint,
                    reprint_reason=reason,
                )
            except (PermissionDeniedError, PrintSafetyError) as exc:
                QMessageBox.warning(self, "Print Blocked", str(exc))
                return

        a4_align = (
            self.profile_service.get_a4_alignment(prof.id, "donation_receipt")
            if prof is not None
            else None
        )
        sx_mm, sy_mm = (0.0, 0.0)
        if a4_align is not None and a4_align.paper_mode.lower() in ("a4", "letter"):
            sx_mm, sy_mm, _, _ = compute_a4_stationery_origin_mm(
                stationery_width_mm=t.width_mm,
                stationery_height_mm=t.height_mm,
                alignment=a4_align,
            )

        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        configure_printer_for_a4_landscape(
            printer,
            printer_name=prof.printer_name if prof else None,
            stationery_x_mm=sx_mm,
            stationery_y_mm=sy_mm,
            stationery_w_mm=t.width_mm,
            stationery_h_mm=t.height_mm,
        )
        dlg = QPrintDialog(printer, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        effective = validate_effective_printer_settings(
            printer,
            stationery_x_mm=sx_mm,
            stationery_y_mm=sy_mm,
            stationery_w_mm=t.width_mm,
            stationery_h_mm=t.height_mm,
        )
        if effective.warnings:
            QMessageBox.warning(self, "Printer Settings / Margin Warning", "\n".join(effective.warnings))

        painter = QPainter()
        if not painter.begin(printer):
            self.print_service.record_print_job(
                self.actor,
                document_type="donation_receipt",
                document_id=self.donation.id,
                document_category="DR",
                template=t,
                printer_profile_id=prof.id if prof else None,
                printer_name=printer.printerName(),
                print_mode=mode,
                outcome="failed",
                is_reprint=is_reprint,
                reprint_reason=reason,
            )
            QMessageBox.critical(self, "Print Failed", "Could not start the printer job.")
            return

        try:
            render_template_to_painter(
                painter,
                t,
                build_receipt_field_data(self.donation),
                offset_x_mm=ox,
                offset_y_mm=oy,
                dpi_x=effective.dpi_x,
                dpi_y=effective.dpi_y,
                context={"document_category": "DR"},
                include_scan=False,
                is_test_print=(mode == "test"),
                use_sample_fallback=False,
                a4_alignment=a4_align,
            )
        finally:
            painter.end()

        self.print_service.record_print_job(
            self.actor,
            document_type="donation_receipt",
            document_id=self.donation.id,
            document_category="DR",
            template=t,
            printer_profile_id=prof.id if prof else None,
            printer_name=printer.printerName(),
            print_mode=mode,
            outcome="submitted",
            is_reprint=is_reprint,
            reprint_reason=reason,
            status_note="Submitted to Windows spooler — verify physical receipt output.",
        )
        if mode == "production":
            self.donation_service.mark_receipt_printed(self.actor, self.donation.id, outcome="submitted")
        QMessageBox.information(
            self,
            "Submitted to Printer",
            "Print job submitted to spooler. Verify physical output on the stationery before filing.",
        )
        self.accept()


class DonationsPage(QWidget):
    """Complete Phase 5 Donations module."""

    def __init__(
        self,
        *,
        donation_service: DonationService,
        template_service: TemplateService,
        profile_service: PrinterProfileService,
        print_service: PrintService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        donor_service=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        self.donation_service = donation_service
        self.template_service = template_service
        self.profile_service = profile_service
        self.print_service = print_service
        self._get_current_user = get_current_user
        self.donor_service = donor_service

        self._donations_cache: list[DonationRecord] = []
        self._csv_preview: CsvPreview | None = None
        self._staged_rows: list[StagedImportRow] = []
        self._mapping_combos: dict[str, QComboBox] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_dashboard_tab(), "Dashboard")
        self.tabs.addTab(self._build_list_tab(), "Donations List")
        self.tabs.addTab(self._build_import_tab(), "Import SMS CSV")
        self.tabs.addTab(self._build_statements_tab(), "Donor Statements")
        root.addWidget(self.tabs, 1)

    def refresh_all(self) -> None:
        user = self._get_current_user()
        if user is None or not user.has_permission(PERM_DATA_READ):
            return
        can_write = user.has_permission(PERM_DATA_WRITE)
        self.dash_add_btn.setEnabled(can_write)
        self.dash_import_btn.setEnabled(can_write)
        self.list_add_btn.setEnabled(can_write)
        self.list_edit_btn.setEnabled(can_write)
        self.list_void_btn.setEnabled(can_write)
        self.list_delete_btn.setEnabled(user.has_permission(PERM_DONATIONS_DELETE))
        self.csv_select_btn.setEnabled(can_write)
        self.csv_validate_btn.setEnabled(can_write and self._csv_preview is not None)
        self.csv_commit_btn.setEnabled(can_write and len(self._staged_rows) > 0)

        self._refresh_dashboard(user)
        self._refresh_list(user)
        self._refresh_import_history(user)

    # ------------------------------------------------------------------
    # Tab 1: Dashboard
    # ------------------------------------------------------------------
    def _build_dashboard_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(14)

        actions = QHBoxLayout()
        self.dash_import_btn = QPushButton("Import Donations CSV")
        self.dash_import_btn.setProperty("class", "secondaryBtn")
        self.dash_import_btn.clicked.connect(lambda: self.tabs.setCurrentIndex(2))
        self.dash_add_btn = QPushButton("+ Add Donation Manually")
        self.dash_add_btn.setProperty("class", "primaryBtn")
        self.dash_add_btn.clicked.connect(self._add_manual_donation)
        view_btn = QPushButton("View & Search Donations")
        view_btn.setProperty("class", "secondaryBtn")
        view_btn.clicked.connect(lambda: self.tabs.setCurrentIndex(1))
        actions.addWidget(self.dash_add_btn)
        actions.addWidget(self.dash_import_btn)
        actions.addWidget(view_btn)
        actions.addStretch()
        layout.addLayout(actions)

        grid = QGridLayout()
        grid.setSpacing(10)
        c1, self.stat_total_amt, self.stat_total_cnt = _make_stat_card("Total Donations", "₹0.00", "0 records")
        c2, self.stat_today_amt, self.stat_today_cnt = _make_stat_card("Today", "₹0.00", "0 records")
        c3, self.stat_month_amt, self.stat_month_cnt = _make_stat_card("This Month", "₹0.00", "0 records")
        c4, self.stat_print_cnt, self.stat_import_cnt = _make_stat_card("Receipts", "0 Printed", "0 pending")
        grid.addWidget(c1, 0, 0)
        grid.addWidget(c2, 0, 1)
        grid.addWidget(c3, 0, 2)
        grid.addWidget(c4, 0, 3)
        layout.addLayout(grid)

        self.method_breakdown_label = QLabel("No donation records yet.")
        self.method_breakdown_label.setProperty("class", "infoBanner")
        self.method_breakdown_label.setWordWrap(True)
        layout.addWidget(self.method_breakdown_label)

        recent_lbl = QLabel("RECENT DONATIONS")
        recent_lbl.setProperty("class", "cardTitle")
        layout.addWidget(recent_lbl)

        self.recent_table = QTableWidget(0, 5)
        self.recent_table.setHorizontalHeaderLabels(["Date", "Donor", "Amount", "Method", "Receipt Status"])
        self.recent_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.recent_table.setAlternatingRowColors(True)
        self.recent_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.recent_table, 1)

        scroll.setWidget(w)
        return scroll

    def _refresh_dashboard(self, user: AuthenticatedUser) -> None:
        stats = self.donation_service.get_dashboard_stats(user)
        self.stat_total_amt.setText(format_paise_indian(stats.total_amount_paise))
        self.stat_total_cnt.setText(f"{stats.total_count} active record(s)")
        self.stat_today_amt.setText(format_paise_indian(stats.today_amount_paise))
        self.stat_today_cnt.setText(f"{stats.today_count} record(s)")
        self.stat_month_amt.setText(format_paise_indian(stats.month_amount_paise))
        self.stat_month_cnt.setText(f"{stats.month_count} record(s)")
        self.stat_print_cnt.setText(f"{stats.printed_count} Printed")
        self.stat_import_cnt.setText(f"{stats.pending_print_count} pending | {stats.imported_count} imported")

        if stats.by_payment_method:
            parts = [f"{k.replace('_',' ').title()}: {format_paise_indian(v)}" for k, v in sorted(stats.by_payment_method.items())]
            self.method_breakdown_label.setText("By Payment Method:  " + "   •   ".join(parts))
        else:
            self.method_breakdown_label.setText(
                "No donations recorded yet. Click '+ Add Donation Manually' or 'Import Donations CSV' to begin."
            )

        self.recent_table.setRowCount(len(stats.recent_donations))
        for i, d in enumerate(stats.recent_donations):
            self.recent_table.setItem(i, 0, QTableWidgetItem(d.donation_date))
            self.recent_table.setItem(i, 1, QTableWidgetItem(d.donor_name))
            self.recent_table.setItem(i, 2, QTableWidgetItem(d.amount_display))
            self.recent_table.setItem(i, 3, QTableWidgetItem(d.payment_method_display))
            self.recent_table.setItem(i, 4, QTableWidgetItem(d.receipt_print_status.title()))

    # ------------------------------------------------------------------
    # Tab 2: Donations List & Search
    # ------------------------------------------------------------------
    def _build_list_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        filters = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search donor, reference, cheque no, or purpose...")
        self.search_input.returnPressed.connect(lambda: self._refresh_list(self._get_current_user()))
        filters.addWidget(self.search_input, 1)

        self.filter_method_combo = QComboBox()
        self.filter_method_combo.addItem("All Methods", None)
        for code, lbl in PAYMENT_METHODS:
            self.filter_method_combo.addItem(lbl, code)
        filters.addWidget(self.filter_method_combo)

        self.filter_source_combo = QComboBox()
        self.filter_source_combo.addItem("All Sources", None)
        self.filter_source_combo.addItem("Manual", "manual")
        self.filter_source_combo.addItem("CSV Import", "csv_import")
        filters.addWidget(self.filter_source_combo)

        self.filter_print_combo = QComboBox()
        self.filter_print_combo.addItem("All Print Status", None)
        self.filter_print_combo.addItem("Printed", "printed")
        self.filter_print_combo.addItem("Pending", "pending")
        filters.addWidget(self.filter_print_combo)

        search_btn = QPushButton("Filter")
        search_btn.setProperty("class", "secondaryBtn")
        search_btn.clicked.connect(lambda: self._refresh_list(self._get_current_user()))
        filters.addWidget(search_btn)
        layout.addLayout(filters)

        bar = QHBoxLayout()
        self.list_add_btn = QPushButton("+ Add Donation")
        self.list_add_btn.setProperty("class", "primaryBtn")
        self.list_add_btn.clicked.connect(self._add_manual_donation)
        self.list_view_btn = QPushButton("View Details")
        self.list_view_btn.setProperty("class", "secondaryBtn")
        self.list_view_btn.clicked.connect(lambda: self._edit_selected(read_only=True))
        self.list_edit_btn = QPushButton("Edit")
        self.list_edit_btn.setProperty("class", "secondaryBtn")
        self.list_edit_btn.clicked.connect(lambda: self._edit_selected(read_only=False))
        self.list_print_btn = QPushButton("Preview / Print Receipt")
        self.list_print_btn.setProperty("class", "secondaryBtn")
        self.list_print_btn.clicked.connect(self._print_selected_receipt)
        self.list_void_btn = QPushButton("Void")
        self.list_void_btn.setProperty("class", "dangerBtn")
        self.list_void_btn.clicked.connect(self._void_selected)
        self.list_delete_btn = QPushButton("Delete Donation")
        self.list_delete_btn.setProperty("class", "dangerBtn")
        self.list_delete_btn.clicked.connect(self._delete_selected)
        for b in (
            self.list_add_btn,
            self.list_view_btn,
            self.list_edit_btn,
            self.list_print_btn,
            self.list_void_btn,
            self.list_delete_btn,
        ):
            bar.addWidget(b)
        bar.addStretch()
        layout.addLayout(bar)

        self.list_table = QTableWidget(0, 9)
        self.list_table.setHorizontalHeaderLabels(
            ["", "Date", "Donor Name", "Amount", "Method", "Cheque / Ref", "Purpose", "Source", "Receipt Status"]
        )
        self.list_table.setColumnWidth(0, 32)
        self.list_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.list_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.list_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.list_table.setAlternatingRowColors(True)
        self.list_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.list_table.horizontalHeader().setStretchLastSection(True)
        bulk_bar, _ = build_bulk_bar(
            self.list_table,
            [
                ("Bulk Void", "secondaryBtn", lambda: self._bulk_donation_action("void")),
                ("Bulk Delete Eligible", "dangerBtn", lambda: self._bulk_donation_action("delete")),
            ],
            parent=w,
        )
        layout.addWidget(bulk_bar)
        layout.addWidget(self.list_table, 1)
        return w

    def _bulk_donation_action(self, action: str) -> None:
        user = self._get_current_user()
        ids = get_checked_ids(self.list_table)
        if user is None or not confirm_bulk_action(self, f"Bulk {action.title()} Donations", ids):
            return
        reason = ""
        if action == "void":
            reason, ok = QInputDialog.getText(self, "Bulk Void Donations", "Void reason:")
            if not ok or not reason.strip():
                return
        res = BulkResult()
        for did in ids:
            try:
                if action == "void":
                    self.donation_service.void_donation(user, did, reason=reason.strip())
                else:
                    self.donation_service.delete_donation(user, did, reason="Bulk delete eligible")
                res.succeeded += 1
            except DonationError as exc:
                res.skipped += 1
                res.messages.append(f"#{did}: {exc}")
            except PermissionDeniedError as exc:
                res.failed += 1
                res.messages.append(f"#{did}: {exc}")
        self.refresh_all()
        show_bulk_summary(self, f"Bulk {action.title()} Donations", res)

    def _refresh_list(self, user: AuthenticatedUser | None) -> None:
        if user is None:
            return
        self._donations_cache = self.donation_service.search_donations(
            user,
            query=self.search_input.text(),
            payment_method=self.filter_method_combo.currentData(),
            source_type=self.filter_source_combo.currentData(),
            print_status=self.filter_print_combo.currentData(),
        )
        self.list_table.setRowCount(len(self._donations_cache))
        for i, d in enumerate(self._donations_cache):
            self.list_table.setItem(i, 0, make_checkbox_item(d.id))
            self.list_table.setItem(i, 1, QTableWidgetItem(d.donation_date))
            self.list_table.setItem(i, 2, QTableWidgetItem(d.donor_name))
            self.list_table.setItem(i, 3, QTableWidgetItem(d.amount_display))
            self.list_table.setItem(i, 4, QTableWidgetItem(d.payment_method_display))
            self.list_table.setItem(i, 5, QTableWidgetItem(d.reference_display))
            self.list_table.setItem(i, 6, QTableWidgetItem(d.purpose))
            self.list_table.setItem(i, 7, QTableWidgetItem("CSV" if d.source_type == "csv_import" else "Manual"))
            status_txt = "VOIDED" if d.status == "voided" else d.receipt_print_status.title()
            self.list_table.setItem(i, 8, QTableWidgetItem(status_txt))

    def _selected_donation(self) -> DonationRecord | None:
        row = self.list_table.currentRow()
        if 0 <= row < len(self._donations_cache):
            return self._donations_cache[row]
        QMessageBox.information(self, "Select Donation", "Please select a donation record first.")
        return None

    def _add_manual_donation(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        dlg = DonationFormDialog(donor_service=self.donor_service, actor=user, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        vals = dlg.values()
        try:
            paise = rupees_to_paise(str(vals["amount_raw"]))
            self.donation_service.create_donation(
                user,
                donor_name=str(vals["donor_name"]),
                donation_date=str(vals["donation_date"]),
                amount_paise=paise,
                payment_method=str(vals["payment_method"]),
                cheque_number=str(vals["cheque_number"]),
                payment_reference=str(vals["payment_reference"]),
                bank_name=str(vals["bank_name"]),
                purpose=str(vals["purpose"]),
                description=str(vals["description"]),
            )
            self.refresh_all()
        except (PermissionDeniedError, DonationError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Save Donation", str(exc))

    def _edit_selected(self, *, read_only: bool) -> None:
        user = self._get_current_user()
        rec = self._selected_donation()
        if user is None or rec is None:
            return
        dlg = DonationFormDialog(record=rec, read_only=read_only, donor_service=self.donor_service, actor=user, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or read_only:
            return
        vals = dlg.values()
        try:
            paise = rupees_to_paise(str(vals["amount_raw"]))
            self.donation_service.update_donation(
                user,
                rec.id,
                donor_name=str(vals["donor_name"]),
                donation_date=str(vals["donation_date"]),
                amount_paise=paise,
                payment_method=str(vals["payment_method"]),
                cheque_number=str(vals["cheque_number"]),
                payment_reference=str(vals["payment_reference"]),
                bank_name=str(vals["bank_name"]),
                purpose=str(vals["purpose"]),
                description=str(vals["description"]),
            )
            self.refresh_all()
        except (PermissionDeniedError, DonationError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Update Donation", str(exc))

    def _void_selected(self) -> None:
        user = self._get_current_user()
        rec = self._selected_donation()
        if user is None or rec is None:
            return
        reason, ok = QInputDialog.getText(
            self,
            "Void Donation",
            f"Enter reason for voiding donation from '{rec.donor_name}' ({rec.amount_display}):",
        )
        if not ok:
            return
        try:
            self.donation_service.void_donation(user, rec.id, reason=reason)
            self.refresh_all()
        except (PermissionDeniedError, DonationError) as exc:
            QMessageBox.warning(self, "Could Not Void Donation", str(exc))

    def _delete_selected(self) -> None:
        user = self._get_current_user()
        rec = self._selected_donation()
        if user is None or rec is None:
            return
        reply = QMessageBox.warning(
            self,
            "Confirm Permanent Deletion",
            f"Permanently delete this donation?\n\n"
            f"Donor: {rec.donor_name}\n"
            f"Amount: {rec.amount_display}\n"
            f"Date: {rec.donation_date}\n\n"
            "Only unprinted, unlinked donations can be permanently deleted. "
            "Printed or linked donations must be Voided instead.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        reason, ok = QInputDialog.getText(
            self,
            "Deletion Reason Required",
            f"Enter reason for permanently deleting donation #{rec.id} ({rec.donor_name}):",
        )
        if not ok:
            return
        try:
            self.donation_service.delete_donation(user, rec.id, reason=reason)
            self.refresh_all()
            QMessageBox.information(self, "Donation Deleted", f"Donation #{rec.id} permanently deleted and logged.")
        except (PermissionDeniedError, DonationError) as exc:
            QMessageBox.warning(self, "Deletion Blocked", str(exc))

    def _print_selected_receipt(self) -> None:
        user = self._get_current_user()
        rec = self._selected_donation()
        if user is None or rec is None:
            return
        if rec.status == "voided":
            QMessageBox.warning(self, "Voided Donation", "Cannot print a receipt for a voided donation.")
            return
        if not user.has_permission(PERM_PRINT_EXECUTE):
            QMessageBox.warning(self, "Permission Denied", "You do not have permission to print receipts.")
            return
        dlg = DonationReceiptPrintDialog(
            donation=rec,
            actor=user,
            donation_service=self.donation_service,
            template_service=self.template_service,
            profile_service=self.profile_service,
            print_service=self.print_service,
            parent=self,
        )
        dlg.exec()
        self.refresh_all()

    # ------------------------------------------------------------------
    # Tab 3: Guided SMS CSV Import
    # ------------------------------------------------------------------
    def _build_import_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        top = QHBoxLayout()
        self.csv_select_btn = QPushButton("1. Select CSV File...")
        self.csv_select_btn.setProperty("class", "secondaryBtn")
        self.csv_select_btn.clicked.connect(self._select_csv)
        self.csv_file_label = QLabel("No CSV file loaded")
        self.csv_file_label.setProperty("class", "muted")
        self.csv_validate_btn = QPushButton("2. Validate & Preview")
        self.csv_validate_btn.setProperty("class", "secondaryBtn")
        self.csv_validate_btn.setEnabled(False)
        self.csv_validate_btn.clicked.connect(self._validate_csv)
        self.include_dups_check = QCheckBox("Import flagged duplicates")
        self.csv_commit_btn = QPushButton("3. Confirm Import")
        self.csv_commit_btn.setProperty("class", "primaryBtn")
        self.csv_commit_btn.setEnabled(False)
        self.csv_commit_btn.clicked.connect(self._commit_csv)
        top.addWidget(self.csv_select_btn)
        top.addWidget(self.csv_file_label, 1)
        top.addWidget(self.csv_validate_btn)
        top.addWidget(self.include_dups_check)
        top.addWidget(self.csv_commit_btn)
        layout.addLayout(top)

        map_card = QFrame()
        map_card.setProperty("class", "card")
        map_grid = QGridLayout(map_card)
        map_grid.setContentsMargins(12, 10, 12, 10)
        map_grid.setSpacing(6)
        for idx, (key, label) in enumerate(IMPORT_TARGET_FIELDS):
            combo = QComboBox()
            combo.addItem("(Skip)", "")
            self._mapping_combos[key] = combo
            r, c = divmod(idx, 3)
            map_grid.addWidget(QLabel(label), r, c * 2)
            map_grid.addWidget(combo, r, c * 2 + 1)
        layout.addWidget(map_card)

        self.csv_summary_label = QLabel("Select a CSV file exported from SMS to map columns and validate rows.")
        self.csv_summary_label.setProperty("class", "infoBanner")
        layout.addWidget(self.csv_summary_label)

        self.staging_table = QTableWidget(0, 7)
        self.staging_table.setHorizontalHeaderLabels(
            ["Exclude", "Row", "Status", "Donor Name", "Date", "Amount", "Validation Message"]
        )
        self.staging_table.setAlternatingRowColors(True)
        self.staging_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.staging_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.staging_table, 1)

        hist_lbl = QLabel("IMPORT HISTORY")
        hist_lbl.setProperty("class", "cardTitle")
        layout.addWidget(hist_lbl)
        self.import_hist_table = QTableWidget(0, 6)
        self.import_hist_table.setHorizontalHeaderLabels(
            ["Date (UTC)", "File Name", "Total", "Imported", "Rejected", "Duplicates"]
        )
        self.import_hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.import_hist_table.horizontalHeader().setStretchLastSection(True)
        self.import_hist_table.setMaximumHeight(160)
        layout.addWidget(self.import_hist_table)

        scroll.setWidget(w)
        return scroll

    def _select_csv(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Select SMS Donations CSV", str(Path.home()), "CSV Files (*.csv);;All Files (*)"
        )
        if not chosen:
            return
        try:
            preview = load_csv_preview(Path(chosen))
        except DonationError as exc:
            QMessageBox.warning(self, "CSV Error", str(exc))
            return
        self._csv_preview = preview
        self._staged_rows = []
        self.csv_file_label.setText(f"{preview.file_name} ({preview.total_rows} rows, {preview.encoding})")
        suggested = guess_column_mapping(preview.headers)
        for key, combo in self._mapping_combos.items():
            combo.clear()
            combo.addItem("(Skip)", "")
            for h in preview.headers:
                combo.addItem(h, h)
            if key in suggested:
                idx = combo.findData(suggested[key])
                if idx >= 0:
                    combo.setCurrentIndex(idx)
        self.csv_validate_btn.setEnabled(True)
        self.csv_commit_btn.setEnabled(False)
        self.csv_summary_label.setText("Review the suggested column mapping, then click '2. Validate & Preview'.")

    def _current_mapping(self) -> dict[str, str]:
        return {k: str(cb.currentData()) for k, cb in self._mapping_combos.items() if cb.currentData()}

    def _validate_csv(self) -> None:
        user = self._get_current_user()
        if user is None or self._csv_preview is None:
            return
        try:
            self._staged_rows = self.donation_service.stage_csv_rows(
                user, self._csv_preview, self._current_mapping()
            )
        except (PermissionDeniedError, DonationError) as exc:
            QMessageBox.warning(self, "Validation Error", str(exc))
            return

        valid_n = sum(1 for r in self._staged_rows if r.status == "valid")
        invalid_n = sum(1 for r in self._staged_rows if r.status == "invalid")
        dup_n = sum(1 for r in self._staged_rows if r.status == "duplicate")
        self.csv_summary_label.setText(
            f"Validation complete: {valid_n} valid  |  {invalid_n} invalid  |  {dup_n} possible duplicate(s)."
        )
        self.staging_table.setRowCount(len(self._staged_rows))
        for i, sr in enumerate(self._staged_rows):
            cb_item = QTableWidgetItem()
            cb_item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            cb_item.setCheckState(Qt.CheckState.Unchecked)
            self.staging_table.setItem(i, 0, cb_item)
            self.staging_table.setItem(i, 1, QTableWidgetItem(str(sr.row_number)))
            st_item = QTableWidgetItem(sr.status.upper())
            if sr.status == "invalid":
                st_item.setForeground(QColor("#dc2626"))
            elif sr.status == "duplicate":
                st_item.setForeground(QColor("#d97706"))
            self.staging_table.setItem(i, 2, st_item)
            self.staging_table.setItem(i, 3, QTableWidgetItem(sr.donor_name))
            self.staging_table.setItem(i, 4, QTableWidgetItem(sr.donation_date))
            self.staging_table.setItem(i, 5, QTableWidgetItem(format_paise_indian(sr.amount_paise) if sr.amount_paise else "-"))
            self.staging_table.setItem(i, 6, QTableWidgetItem(sr.error_message))
        self.csv_commit_btn.setEnabled(bool(self._staged_rows))

    def _commit_csv(self) -> None:
        user = self._get_current_user()
        if user is None or self._csv_preview is None or not self._staged_rows:
            return
        for i, sr in enumerate(self._staged_rows):
            item = self.staging_table.item(i, 0)
            sr.excluded = item is not None and item.checkState() == Qt.CheckState.Checked
        try:
            batch = self.donation_service.commit_csv_import(
                user,
                self._csv_preview,
                self._current_mapping(),
                self._staged_rows,
                include_duplicates=self.include_dups_check.isChecked(),
            )
            QMessageBox.information(
                self,
                "Import Complete",
                f"File: {batch.source_file_name}\n"
                f"Imported: {batch.accepted_rows}  |  Rejected/Excluded: {batch.rejected_rows}  |  Duplicates skipped: {batch.duplicate_rows}",
            )
            self._staged_rows = []
            self.staging_table.setRowCount(0)
            self.csv_commit_btn.setEnabled(False)
            self.refresh_all()
        except (PermissionDeniedError, DonationError) as exc:
            QMessageBox.warning(self, "Import Failed", str(exc))

    def _refresh_import_history(self, user: AuthenticatedUser) -> None:
        batches = self.donation_service.list_import_history(user)
        self.import_hist_table.setRowCount(len(batches))
        for i, b in enumerate(batches):
            self.import_hist_table.setItem(i, 0, QTableWidgetItem(b.imported_at))
            self.import_hist_table.setItem(i, 1, QTableWidgetItem(b.source_file_name))
            self.import_hist_table.setItem(i, 2, QTableWidgetItem(str(b.total_rows)))
            self.import_hist_table.setItem(i, 3, QTableWidgetItem(str(b.accepted_rows)))
            self.import_hist_table.setItem(i, 4, QTableWidgetItem(str(b.rejected_rows)))
            self.import_hist_table.setItem(i, 5, QTableWidgetItem(str(b.duplicate_rows)))

    # ------------------------------------------------------------------
    # Tab 4: Donor Statements
    # ------------------------------------------------------------------
    def _build_statements_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        bar = QHBoxLayout()
        self.stmt_donor_input = QLineEdit()
        self.stmt_donor_input.setPlaceholderText("Enter donor name...")
        self.stmt_from = QDateEdit()
        self.stmt_from.setCalendarPopup(True)
        self.stmt_from.setDisplayFormat("dd-MM-yyyy")
        self.stmt_from.setDate(QDate(QDate.currentDate().year(), 1, 1))
        self.stmt_to = QDateEdit()
        self.stmt_to.setCalendarPopup(True)
        self.stmt_to.setDisplayFormat("dd-MM-yyyy")
        self.stmt_to.setDate(QDate.currentDate())
        gen_btn = QPushButton("Generate Statement")
        gen_btn.setProperty("class", "primaryBtn")
        gen_btn.clicked.connect(self._generate_statement)
        bar.addWidget(QLabel("Donor:"))
        bar.addWidget(self.stmt_donor_input, 1)
        bar.addWidget(QLabel("From:"))
        bar.addWidget(self.stmt_from)
        bar.addWidget(QLabel("To:"))
        bar.addWidget(self.stmt_to)
        bar.addWidget(gen_btn)
        layout.addLayout(bar)

        self.stmt_summary = QLabel("Enter a donor name and date range to view their statement.")
        self.stmt_summary.setProperty("class", "infoBanner")
        layout.addWidget(self.stmt_summary)

        self.stmt_table = QTableWidget(0, 5)
        self.stmt_table.setHorizontalHeaderLabels(["Date", "Amount", "Method", "Reference", "Purpose"])
        self.stmt_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.stmt_table.setAlternatingRowColors(True)
        self.stmt_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.stmt_table, 1)
        return w

    def _generate_statement(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        name = self.stmt_donor_input.text().strip()
        if not name:
            QMessageBox.information(self, "Donor Name", "Enter a donor name to generate the statement.")
            return
        stmt = self.donation_service.get_donor_statement(
            user,
            donor_name=name,
            date_from=self.stmt_from.date().toString("yyyy-MM-dd"),
            date_to=self.stmt_to.date().toString("yyyy-MM-dd"),
        )
        self.stmt_summary.setText(
            f"Donor: {stmt.donor_name}  |  Records: {len(stmt.donations)}  |  "
            f"Total: {format_paise_indian(stmt.total_amount_paise)}"
        )
        self.stmt_table.setRowCount(len(stmt.donations))
        for i, d in enumerate(stmt.donations):
            self.stmt_table.setItem(i, 0, QTableWidgetItem(d.donation_date))
            self.stmt_table.setItem(i, 1, QTableWidgetItem(d.amount_display))
            self.stmt_table.setItem(i, 2, QTableWidgetItem(d.payment_method_display))
            self.stmt_table.setItem(i, 3, QTableWidgetItem(d.reference_display))
            self.stmt_table.setItem(i, 4, QTableWidgetItem(d.purpose))
