"""Phase 7 Voucher Management UI: CP (Cash) & BP (Bank) using shared 190 × 126 mm stationery."""

from __future__ import annotations

from collections.abc import Callable

from PySide6.QtCore import QDate, Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDateEdit,
    QDialog,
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
    PERM_PRINT_EXECUTE,
    PERM_VOUCHERS_DELETE,
    AuthenticatedUser,
    PermissionDeniedError,
)
from app.domain.amount_words import amount_to_words, format_paise_indian, rupees_to_paise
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
from app.services.cheque_service import ChequeRecord, ChequeService
from app.services.print_service import PrintSafetyError, PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.template_service import TemplateService
from app.services.voucher_service import (
    DESCRIPTION_PRESETS,
    VOUCHER_CATEGORIES,
    VoucherError,
    VoucherRecord,
    VoucherService,
    build_voucher_field_data,
    generate_voucher_description,
    previous_month_label,
)


def _stat_card(title: str, value: str, sub: str = "") -> tuple[QFrame, QLabel, QLabel]:
    card = QFrame()
    card.setProperty("class", "card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(14, 10, 14, 10)
    layout.setSpacing(3)
    t = QLabel(title.upper())
    t.setProperty("class", "cardTitle")
    v = QLabel(value)
    v.setProperty("class", "cardValue")
    s = QLabel(sub)
    s.setProperty("class", "muted")
    layout.addWidget(t)
    layout.addWidget(v)
    layout.addWidget(s)
    return card, v, s


class VoucherFormDialog(QDialog):
    """Create or edit a Cash Payment (CP) or Bank Payment (BP) voucher."""

    def __init__(
        self,
        *,
        cheques: list[ChequeRecord],
        record: VoucherRecord | None = None,
        read_only: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.record = record
        self.setWindowTitle(
            f"Voucher Details — {record.voucher_number}"
            if (record and read_only)
            else (f"Edit Voucher — {record.voucher_number}" if record else "New Payment Voucher (CP / BP)")
        )
        self.setModal(True)
        self.setFixedWidth(530)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(7)

        self.cat_combo = QComboBox()
        for code, lbl in VOUCHER_CATEGORIES:
            self.cat_combo.addItem(lbl, code)
        if record:
            idx = self.cat_combo.findData(record.category)
            if idx >= 0:
                self.cat_combo.setCurrentIndex(idx)
            self.cat_combo.setEnabled(False)
        self.cat_combo.currentIndexChanged.connect(self._on_category_changed)
        form.addRow("Category *", self.cat_combo)

        self.date_input = QDateEdit()
        self.date_input.setCalendarPopup(True)
        self.date_input.setDisplayFormat("dd-MM-yyyy")
        self.date_input.setDate(
            QDate.fromString(record.voucher_date, "yyyy-MM-dd") if record else QDate.currentDate()
        )
        form.addRow("Voucher Date *", self.date_input)

        self.cheque_combo = QComboBox()
        self.cheque_combo.addItem("(No linked cheque)", None)
        for c in cheques:
            if c.lifecycle_status == "cancelled":
                continue
            self.cheque_combo.addItem(f"#{c.cheque_number} — {c.payee_name} ({c.amount_display})", c.id)
        if record and record.cheque_id is not None:
            idx = self.cheque_combo.findData(record.cheque_id)
            if idx >= 0:
                self.cheque_combo.setCurrentIndex(idx)
        self.cheque_combo.currentIndexChanged.connect(lambda _i: self._on_cheque_selected(cheques))
        form.addRow("Link Cheque (BP only)", self.cheque_combo)

        self.payee_input = QLineEdit(record.payee_or_source if record else "")
        self.payee_input.setPlaceholderText("Payee / recipient name")
        form.addRow("Payee *", self.payee_input)

        self.amount_input = QLineEdit(f"{record.amount_paise / 100:.2f}" if record else "")
        self.amount_input.setPlaceholderText("e.g. 5000.00")
        self.amount_input.textChanged.connect(self._update_words)
        form.addRow("Amount (₹) *", self.amount_input)

        self.words_label = QLabel("Rupees Zero Only")
        self.words_label.setProperty("class", "infoBanner")
        self.words_label.setWordWrap(True)
        form.addRow("In Words", self.words_label)

        self.mode_combo = QComboBox()
        for code, lbl in (
            ("cash", "Cash"),
            ("cheque", "Cheque"),
            ("bank_transfer", "Bank Transfer"),
            ("dd", "DD"),
            ("other", "Other"),
        ):
            self.mode_combo.addItem(lbl, code)
        if record:
            idx = self.mode_combo.findData(record.payment_mode)
            if idx >= 0:
                self.mode_combo.setCurrentIndex(idx)
        form.addRow("Payment Mode", self.mode_combo)

        self.ref_input = QLineEdit(record.payment_reference if record else "")
        self.ref_input.setPlaceholderText("Supporting ref / bank ref")
        form.addRow("Reference", self.ref_input)

        # Description presets (Phase 7.1)
        self._auto_desc_mode = False
        self._updating_desc = False
        preset_row = QHBoxLayout()
        self.preset_combo = QComboBox()
        for code, lbl in DESCRIPTION_PRESETS:
            self.preset_combo.addItem(lbl, code)
        self.preset_combo.currentIndexChanged.connect(self._on_preset_changed)
        self.regen_btn = QPushButton("Regenerate")
        self.regen_btn.setProperty("class", "secondaryBtn")
        self.regen_btn.setToolTip("Regenerate description from selected preset and current values")
        self.regen_btn.clicked.connect(self._regenerate_description)
        preset_row.addWidget(self.preset_combo, 1)
        preset_row.addWidget(self.regen_btn)
        form.addRow("Description Preset", preset_row)

        self.work_date_input = QDateEdit()
        self.work_date_input.setCalendarPopup(True)
        self.work_date_input.setDisplayFormat("dd-MM-yyyy")
        self.work_date_input.setDate(self.date_input.date())
        self.work_date_input.dateChanged.connect(lambda _d: self._maybe_auto_update_desc())
        self.work_date_label = QLabel("Work Date")
        form.addRow(self.work_date_label, self.work_date_input)

        self.period_input = QLineEdit()
        self.period_input.setPlaceholderText("e.g. November 2026")
        self.period_input.textChanged.connect(lambda _t: self._maybe_auto_update_desc())
        self.period_label = QLabel("Month / Period")
        form.addRow(self.period_label, self.period_input)

        self.details_input = QLineEdit()
        self.details_input.setPlaceholderText("Purpose / details for description")
        self.details_input.textChanged.connect(lambda _t: self._maybe_auto_update_desc())
        self.details_label = QLabel("Details")
        form.addRow(self.details_label, self.details_input)

        self.purpose_input = QTextEdit(record.purpose if record else "")
        self.purpose_input.setFixedHeight(64)
        self.purpose_input.setPlaceholderText("Payment purpose / description")
        self.purpose_input.textChanged.connect(self._on_manual_desc_edit)
        form.addRow("Purpose / Description", self.purpose_input)
        layout.addLayout(form)

        self.payee_input.textChanged.connect(lambda _t: self._maybe_auto_update_desc())
        self.date_input.dateChanged.connect(self._on_voucher_date_changed)
        self._sync_preset_fields()

        if read_only:
            for w in (
                self.cat_combo,
                self.date_input,
                self.cheque_combo,
                self.payee_input,
                self.amount_input,
                self.mode_combo,
                self.ref_input,
                self.purpose_input,
            ):
                w.setEnabled(False)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Close" if read_only else "Cancel")
        cancel_btn.setProperty("class", "secondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(cancel_btn)
        if not read_only:
            save_btn = QPushButton("Save Voucher")
            save_btn.setProperty("class", "primaryBtn")
            save_btn.clicked.connect(self.accept)
            btns.addWidget(save_btn)
        layout.addLayout(btns)

        self._update_words()
        if not read_only:
            self._on_category_changed()

    def _on_category_changed(self) -> None:
        cat = str(self.cat_combo.currentData())
        self.cheque_combo.setEnabled(cat in ("BP", "CONTRA", "BR") and self.record is None)
        if cat == "CP":
            self.cheque_combo.setCurrentIndex(0)
            idx = self.mode_combo.findData("cash")
            if idx >= 0 and self.record is None:
                self.mode_combo.setCurrentIndex(idx)

    def _on_cheque_selected(self, cheques: list[ChequeRecord]) -> None:
        if self.record is not None:
            return
        cid = self.cheque_combo.currentData()
        if cid is None:
            return
        chq = next((x for x in cheques if x.id == int(cid)), None)
        if chq is not None:
            self.payee_input.setText(chq.payee_name)
            self.amount_input.setText(f"{chq.amount_paise / 100:.2f}")
            self.ref_input.setText(chq.cheque_number)
            idx = self.mode_combo.findData("cheque")
            if idx >= 0:
                self.mode_combo.setCurrentIndex(idx)

    def _on_voucher_date_changed(self) -> None:
        if str(self.preset_combo.currentData()) == "salary" and not self.period_input.text().strip():
            self.period_input.setText(previous_month_label(self.date_input.date().toString("yyyy-MM-dd")))
        self._maybe_auto_update_desc()

    def _sync_preset_fields(self) -> None:
        preset = str(self.preset_combo.currentData() or "other")
        is_hon = preset == "honorarium"
        is_period = preset in ("salary", "rent")
        is_det = preset in ("travel", "reimbursement")
        self.work_date_label.setVisible(is_hon)
        self.work_date_input.setVisible(is_hon)
        self.period_label.setVisible(is_period)
        self.period_input.setVisible(is_period)
        self.details_label.setVisible(is_det)
        self.details_input.setVisible(is_det)
        self.regen_btn.setEnabled(preset != "other" and self.purpose_input.isEnabled())

    def _on_preset_changed(self) -> None:
        preset = str(self.preset_combo.currentData() or "other")
        if preset == "salary" and not self.period_input.text().strip():
            self.period_input.setText(previous_month_label(self.date_input.date().toString("yyyy-MM-dd")))
        self._sync_preset_fields()
        if preset != "other":
            self._regenerate_description()
        else:
            self._auto_desc_mode = False

    def _on_manual_desc_edit(self) -> None:
        if not self._updating_desc:
            # Stop auto-overwriting once the user edits the generated description manually.
            self._auto_desc_mode = False

    def _maybe_auto_update_desc(self) -> None:
        if self._auto_desc_mode:
            self._regenerate_description()

    def _regenerate_description(self) -> None:
        preset = str(self.preset_combo.currentData() or "other")
        if preset == "other":
            return
        text_val = generate_voucher_description(
            preset,
            paid_to=self.payee_input.text(),
            voucher_date_iso=self.date_input.date().toString("yyyy-MM-dd"),
            work_date_iso=self.work_date_input.date().toString("yyyy-MM-dd"),
            month_period=self.period_input.text(),
            details=self.details_input.text(),
        )
        self._updating_desc = True
        try:
            self.purpose_input.setPlainText(text_val)
            self._auto_desc_mode = True
        finally:
            self._updating_desc = False

    def _update_words(self) -> None:
        raw = self.amount_input.text().strip()
        if not raw:
            self.words_label.setText("Enter an amount to preview in words")
            return
        try:
            self.words_label.setText(amount_to_words(raw))
        except ValueError:
            self.words_label.setText("Enter a valid positive number")

    def values(self) -> dict[str, object]:
        return {
            "category": str(self.cat_combo.currentData()),
            "voucher_date": self.date_input.date().toString("yyyy-MM-dd"),
            "cheque_id": self.cheque_combo.currentData(),
            "payee_or_source": self.payee_input.text().strip(),
            "amount_raw": self.amount_input.text().strip(),
            "payment_mode": str(self.mode_combo.currentData()),
            "payment_reference": self.ref_input.text().strip(),
            "purpose": self.purpose_input.toPlainText().strip(),
        }


class VoucherPrintDialog(QDialog):
    """Preview & print CP/BP voucher on the shared 190 × 126 mm `payment_voucher` template."""

    def __init__(
        self,
        *,
        voucher: VoucherRecord,
        actor: AuthenticatedUser,
        template_service: TemplateService,
        profile_service: PrinterProfileService,
        print_service: PrintService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.voucher = voucher
        self.actor = actor
        self.template_service = template_service
        self.profile_service = profile_service
        self.print_service = print_service

        self.setWindowTitle(f"Print {voucher.heading_text} — {voucher.voucher_number}")
        self.setModal(True)
        self.resize(840, 620)

        layout = QVBoxLayout(self)
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Shared Voucher Template:"))
        self.template_combo = QComboBox()
        templates = self.template_service.list_templates(
            actor, template_type="payment_voucher", include_archived=False
        )
        for t in templates:
            tag = " [ACTIVE]" if t.is_active else ""
            self.template_combo.addItem(f"{t.template_name} v{t.version_number} ({t.status}){tag}", t.id)
        if not templates:
            self.template_combo.addItem("(No Shared Voucher template configured)", None)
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

        self.preview_viewport = PreviewViewport(self)
        layout.addWidget(self.preview_viewport, 1)

        btns = QHBoxLayout()
        close_btn = QPushButton("Close")
        close_btn.setProperty("class", "secondaryBtn")
        close_btn.clicked.connect(self.reject)
        test_btn = QPushButton("Test Print (Plain Paper)")
        test_btn.setProperty("class", "secondaryBtn")
        test_btn.clicked.connect(lambda: self._do_print(mode="test"))
        self.prod_btn = QPushButton("Production Print")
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
                "No Shared Voucher (190 × 126 mm) template exists yet. Create & approve one in Print Designer."
            )
            self.prod_btn.setEnabled(False)
            return
        t = self.template_service.get_template(self.actor, int(tid))
        pid = self.printer_combo.currentData()
        ox, oy = (
            self.profile_service.compute_total_offset(int(pid), "payment_voucher")
            if pid is not None
            else (0.0, 0.0)
        )
        a4_align = self.profile_service.get_a4_alignment(int(pid), "payment_voucher") if pid is not None else None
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
        render_template_to_painter(
            painter,
            t,
            build_voucher_field_data(self.voucher),
            offset_x_mm=ox,
            offset_y_mm=oy,
            dpi_x=dpi,
            dpi_y=dpi,
            context={"document_category": self.voucher.category},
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
            return
        t = self.template_service.get_template(self.actor, int(tid))
        pid = self.printer_combo.currentData()
        prof = self.profile_service.get_profile(self.actor, int(pid)) if pid is not None else None
        ox, oy = (
            self.profile_service.compute_total_offset(prof.id, "payment_voucher")
            if prof is not None
            else (0.0, 0.0)
        )
        if mode == "production":
            if prof is None:
                QMessageBox.warning(self, "Printer Required", "Configure and select a printer profile first.")
                return
            try:
                self.print_service.validate_production_print(
                    self.actor,
                    t,
                    document_category=self.voucher.category,
                )
            except (PermissionDeniedError, PrintSafetyError) as exc:
                QMessageBox.warning(self, "Print Blocked", str(exc))
                return

        a4_align = (
            self.profile_service.get_a4_alignment(prof.id, "payment_voucher")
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
                document_type="payment_voucher",
                document_id=self.voucher.id,
                document_category=self.voucher.category,
                template=t,
                printer_profile_id=prof.id if prof else None,
                printer_name=printer.printerName(),
                print_mode=mode,
                outcome="failed",
            )
            QMessageBox.critical(self, "Print Failed", "Could not start the printer job.")
            return

        try:
            render_template_to_painter(
                painter,
                t,
                build_voucher_field_data(self.voucher),
                offset_x_mm=ox,
                offset_y_mm=oy,
                dpi_x=effective.dpi_x,
                dpi_y=effective.dpi_y,
                context={"document_category": self.voucher.category},
                include_scan=False,
                is_test_print=(mode == "test"),
                use_sample_fallback=False,
                a4_alignment=a4_align,
            )
        finally:
            painter.end()

        self.print_service.record_print_job(
            self.actor,
            document_type="payment_voucher",
            document_id=self.voucher.id,
            document_category=self.voucher.category,
            template=t,
            printer_profile_id=prof.id if prof else None,
            printer_name=printer.printerName(),
            print_mode=mode,
            outcome="submitted",
            status_note="Submitted to Windows spooler — verify physical voucher output.",
        )
        QMessageBox.information(self, "Submitted", "Voucher print job submitted to Windows spooler.")
        self.accept()


class VouchersPage(QWidget):
    """Phase 7 Cash (CP) & Bank (BP) Voucher Management module."""

    def __init__(
        self,
        *,
        voucher_service: VoucherService,
        cheque_service: ChequeService,
        template_service: TemplateService,
        profile_service: PrinterProfileService,
        print_service: PrintService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        self.voucher_service = voucher_service
        self.cheque_service = cheque_service
        self.template_service = template_service
        self.profile_service = profile_service
        self.print_service = print_service
        self._get_current_user = get_current_user
        self._vouchers_cache: list[VoucherRecord] = []

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_vouchers_tab(), "Vouchers & Dashboard")
        self.tabs.addTab(self._build_history_tab(), "Print History")
        root.addWidget(self.tabs, 1)

    def refresh_all(self) -> None:
        user = self._get_current_user()
        if user is None or not user.has_permission(PERM_DATA_READ):
            return
        can_write = user.has_permission(PERM_DATA_WRITE)
        for b in (self.new_btn, self.edit_btn, self.cancel_btn):
            b.setEnabled(can_write)
        self.delete_btn.setEnabled(user.has_permission(PERM_VOUCHERS_DELETE))
        self._refresh_list(user)
        self._refresh_print_history(user)

    def _build_vouchers_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        cards = QGridLayout()
        c1, self.v_total, self.v_cancelled = _stat_card("Total Vouchers", "0", "0 cancelled")
        c2, self.v_cp_cnt, self.v_cp_amt = _stat_card("Cash Vouchers (CP)", "0", "₹0.00")
        c3, self.v_bp_cnt, self.v_bp_amt = _stat_card("Bank Vouchers (BP)", "0", "₹0.00")
        cards.addWidget(c1, 0, 0)
        cards.addWidget(c2, 0, 1)
        cards.addWidget(c3, 0, 2)
        layout.addLayout(cards)

        filters = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search voucher no, payee, purpose, cheque no...")
        self.search_input.returnPressed.connect(lambda: self._refresh_list(self._get_current_user()))
        filters.addWidget(self.search_input, 1)
        self.cat_filter = QComboBox()
        self.cat_filter.addItem("All Categories", None)
        self.cat_filter.addItem("Cash Payment (CP)", "CP")
        self.cat_filter.addItem("Bank Payment (BP)", "BP")
        filters.addWidget(self.cat_filter)
        self.status_filter = QComboBox()
        self.status_filter.addItem("All Status", None)
        self.status_filter.addItem("Active", "active")
        self.status_filter.addItem("Cancelled / Voided", "voided")
        filters.addWidget(self.status_filter)
        f_btn = QPushButton("Filter")
        f_btn.setProperty("class", "secondaryBtn")
        f_btn.clicked.connect(lambda: self._refresh_list(self._get_current_user()))
        filters.addWidget(f_btn)
        layout.addLayout(filters)

        bar = QHBoxLayout()
        self.new_btn = QPushButton("+ New Voucher")
        self.new_btn.setProperty("class", "primaryBtn")
        self.new_btn.clicked.connect(self._new_voucher)
        self.view_btn = QPushButton("View")
        self.view_btn.setProperty("class", "secondaryBtn")
        self.view_btn.clicked.connect(lambda: self._edit_selected(read_only=True))
        self.edit_btn = QPushButton("Edit")
        self.edit_btn.setProperty("class", "secondaryBtn")
        self.edit_btn.clicked.connect(lambda: self._edit_selected(read_only=False))
        self.print_btn = QPushButton("Preview / Print")
        self.print_btn.setProperty("class", "secondaryBtn")
        self.print_btn.clicked.connect(self._print_selected)
        self.cancel_btn = QPushButton("Cancel Voucher")
        self.cancel_btn.setProperty("class", "dangerBtn")
        self.cancel_btn.clicked.connect(self._cancel_selected)
        self.delete_btn = QPushButton("Delete Voucher")
        self.delete_btn.setProperty("class", "dangerBtn")
        self.delete_btn.clicked.connect(self._delete_selected)
        for b in (self.new_btn, self.view_btn, self.edit_btn, self.print_btn, self.cancel_btn, self.delete_btn):
            bar.addWidget(b)
        bar.addStretch()
        layout.addLayout(bar)

        self.table = QTableWidget(0, 8)
        self.table.setHorizontalHeaderLabels(
            ["", "Voucher No", "Category", "Date", "Payee", "Amount", "Linked Cheque", "Status"]
        )
        self.table.setColumnWidth(0, 32)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        bulk_bar, _ = build_bulk_bar(
            self.table,
            [
                ("Bulk Cancel", "secondaryBtn", lambda: self._bulk_voucher_action("cancel")),
                ("Bulk Delete Eligible", "dangerBtn", lambda: self._bulk_voucher_action("delete")),
            ],
            parent=w,
        )
        layout.addWidget(bulk_bar)
        layout.addWidget(self.table, 1)
        return w

    def _bulk_voucher_action(self, action: str) -> None:
        user = self._get_current_user()
        ids = get_checked_ids(self.table)
        if user is None or not confirm_bulk_action(self, f"Bulk {action.title()} Vouchers", ids):
            return
        reason = ""
        if action == "cancel":
            reason, ok = QInputDialog.getText(self, "Bulk Cancel Vouchers", "Cancellation reason:")
            if not ok or not reason.strip():
                return
        res = BulkResult()
        for vid in ids:
            try:
                if action == "cancel":
                    self.voucher_service.cancel_voucher(user, vid, reason=reason.strip())
                else:
                    self.voucher_service.delete_voucher(user, vid, reason="Bulk delete eligible")
                res.succeeded += 1
            except VoucherError as exc:
                res.skipped += 1
                res.messages.append(f"#{vid}: {exc}")
            except PermissionDeniedError as exc:
                res.failed += 1
                res.messages.append(f"#{vid}: {exc}")
        self.refresh_all()
        show_bulk_summary(self, f"Bulk {action.title()} Vouchers", res)

    def _refresh_list(self, user: AuthenticatedUser | None) -> None:
        if user is None:
            return
        stats = self.voucher_service.get_dashboard_stats(user)
        self.v_total.setText(str(stats.total_count))
        self.v_cancelled.setText(f"{stats.cancelled_count} cancelled")
        self.v_cp_cnt.setText(str(stats.cp_count))
        self.v_cp_amt.setText(format_paise_indian(stats.cp_amount_paise))
        self.v_bp_cnt.setText(str(stats.bp_count))
        self.v_bp_amt.setText(format_paise_indian(stats.bp_amount_paise))

        self._vouchers_cache = self.voucher_service.search_vouchers(
            user,
            query=self.search_input.text(),
            category=self.cat_filter.currentData(),
            status=self.status_filter.currentData(),
        )
        self.table.setRowCount(len(self._vouchers_cache))
        for i, v in enumerate(self._vouchers_cache):
            self.table.setItem(i, 0, make_checkbox_item(v.id))
            self.table.setItem(i, 1, QTableWidgetItem(v.voucher_number))
            self.table.setItem(i, 2, QTableWidgetItem(v.category))
            self.table.setItem(i, 3, QTableWidgetItem(v.voucher_date))
            self.table.setItem(i, 4, QTableWidgetItem(v.payee_or_source))
            self.table.setItem(i, 5, QTableWidgetItem(v.amount_display))
            self.table.setItem(i, 6, QTableWidgetItem(v.cheque_number or "-"))
            self.table.setItem(i, 7, QTableWidgetItem("Cancelled" if v.status == "voided" else "Active"))

    def _selected_voucher(self) -> VoucherRecord | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._vouchers_cache):
            return self._vouchers_cache[row]
        QMessageBox.information(self, "Select Voucher", "Please select a voucher first.")
        return None

    def _new_voucher(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        cheques = self.cheque_service.search_cheques(user, limit=200)
        dlg = VoucherFormDialog(cheques=cheques, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        v = dlg.values()
        try:
            paise = rupees_to_paise(str(v["amount_raw"]))
            self.voucher_service.create_voucher(
                user,
                category=str(v["category"]),
                voucher_date=str(v["voucher_date"]),
                payee_or_source=str(v["payee_or_source"]),
                amount_paise=paise,
                payment_mode=str(v["payment_mode"]),
                payment_reference=str(v["payment_reference"]),
                purpose=str(v["purpose"]),
                cheque_id=v["cheque_id"],
            )
            self.refresh_all()
        except (PermissionDeniedError, VoucherError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Create Voucher", str(exc))

    def _edit_selected(self, *, read_only: bool) -> None:
        user = self._get_current_user()
        rec = self._selected_voucher()
        if user is None or rec is None:
            return
        cheques = self.cheque_service.search_cheques(user, limit=200)
        dlg = VoucherFormDialog(cheques=cheques, record=rec, read_only=read_only, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or read_only:
            return
        v = dlg.values()
        try:
            paise = rupees_to_paise(str(v["amount_raw"]))
            self.voucher_service.update_voucher(
                user,
                rec.id,
                voucher_date=str(v["voucher_date"]),
                payee_or_source=str(v["payee_or_source"]),
                amount_paise=paise,
                payment_mode=str(v["payment_mode"]),
                payment_reference=str(v["payment_reference"]),
                purpose=str(v["purpose"]),
            )
            self.refresh_all()
        except (PermissionDeniedError, VoucherError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Update Voucher", str(exc))

    def _cancel_selected(self) -> None:
        user = self._get_current_user()
        rec = self._selected_voucher()
        if user is None or rec is None:
            return
        reason, ok = QInputDialog.getText(
            self, "Cancel Voucher", f"Enter cancellation reason for voucher '{rec.voucher_number}':"
        )
        if not ok:
            return
        try:
            self.voucher_service.cancel_voucher(user, rec.id, reason=reason)
            self.refresh_all()
        except (PermissionDeniedError, VoucherError) as exc:
            QMessageBox.warning(self, "Could Not Cancel Voucher", str(exc))

    def _delete_selected(self) -> None:
        user = self._get_current_user()
        rec = self._selected_voucher()
        if user is None or rec is None:
            return
        reply = QMessageBox.warning(
            self,
            "Confirm Permanent Deletion",
            f"Permanently delete voucher?\n\n"
            f"Voucher No: {rec.voucher_number}\n"
            f"Type: {rec.category}\n"
            f"Recipient: {rec.payee_or_source}\n"
            f"Amount: {rec.amount_display}\n"
            f"Date: {rec.voucher_date}\n\n"
            "Only unprinted, unlinked vouchers can be permanently deleted. "
            "Printed or linked vouchers must be Cancelled instead.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        reason, ok = QInputDialog.getText(
            self,
            "Deletion Reason Required",
            f"Enter reason for permanently deleting voucher '{rec.voucher_number}':",
        )
        if not ok:
            return
        try:
            self.voucher_service.delete_voucher(user, rec.id, reason=reason)
            self.refresh_all()
            QMessageBox.information(self, "Voucher Deleted", f"Voucher '{rec.voucher_number}' permanently deleted and logged.")
        except (PermissionDeniedError, VoucherError) as exc:
            QMessageBox.warning(self, "Deletion Blocked", str(exc))

    def _print_selected(self) -> None:
        user = self._get_current_user()
        rec = self._selected_voucher()
        if user is None or rec is None:
            return
        if rec.status == "voided":
            QMessageBox.warning(self, "Cancelled Voucher", "Cannot print a cancelled voucher.")
            return
        if not user.has_permission(PERM_PRINT_EXECUTE):
            QMessageBox.warning(self, "Permission Denied", "You do not have print permission.")
            return
        dlg = VoucherPrintDialog(
            voucher=rec,
            actor=user,
            template_service=self.template_service,
            profile_service=self.profile_service,
            print_service=self.print_service,
            parent=self,
        )
        dlg.exec()
        self.refresh_all()

    def _build_history_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        self.hist_table = QTableWidget(0, 6)
        self.hist_table.setHorizontalHeaderLabels(
            ["Submitted (UTC)", "Category", "Voucher ID", "Printer", "Mode", "Outcome"]
        )
        self.hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.hist_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.hist_table, 1)
        return w

    def _refresh_print_history(self, user: AuthenticatedUser) -> None:
        rows = [
            j
            for j in self.print_service.list_print_history(user)
            if j.document_type == "payment_voucher"
        ]
        self.hist_table.setRowCount(len(rows))
        for i, j in enumerate(rows):
            self.hist_table.setItem(i, 0, QTableWidgetItem(j.submitted_at))
            self.hist_table.setItem(i, 1, QTableWidgetItem(j.document_category or "CP/BP"))
            self.hist_table.setItem(i, 2, QTableWidgetItem(str(j.document_id)))
            self.hist_table.setItem(i, 3, QTableWidgetItem(j.printer_name or "-"))
            self.hist_table.setItem(i, 4, QTableWidgetItem(j.print_mode))
            self.hist_table.setItem(i, 5, QTableWidgetItem(j.outcome))
