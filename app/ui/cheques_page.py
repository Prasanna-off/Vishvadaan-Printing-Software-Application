"""Phase 6 Cheque Management UI: List/Dashboard, Cheque Books, Scholarship CSV Import & Front/Back Print."""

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
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import (
    PERM_CHEQUES_DELETE,
    PERM_DATA_READ,
    PERM_DATA_WRITE,
    PERM_PRINT_EXECUTE,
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
from app.services.cheque_service import (
    CHEQUE_CATEGORIES,
    CHEQUE_IMPORT_TARGET_FIELDS,
    CHEQUE_LIFECYCLE_STATUSES,
    SCHOLARSHIP_CATEGORIES,
    ChequeBookRecord,
    ChequeError,
    ChequeRecord,
    ChequeService,
    StagedChequeRow,
    build_cheque_back_field_data,
    build_cheque_front_field_data,
    default_crossing_for_category,
    guess_cheque_column_mapping,
    parse_cheque_date,
)
from app.services.donation_service import CsvPreview, DonationError, load_csv_preview
from app.services.print_service import PrintSafetyError, PrintService
from app.services.printer_profile_service import PrinterProfileService
from app.services.template_service import TemplateService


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


class ChequeFormDialog(QDialog):
    """Manual cheque creation & editing dialog."""

    def __init__(
        self,
        *,
        books: list[ChequeBookRecord],
        record: ChequeRecord | None = None,
        read_only: bool = False,
        student_service=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.record = record
        self.setWindowTitle("Cheque Details" if read_only else ("Edit Cheque" if record else "New Cheque"))
        self.setModal(True)
        self.setFixedWidth(540)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(7)

        self.book_combo = QComboBox()
        self.book_combo.addItem("(No cheque book selected)", None)
        for b in books:
            self.book_combo.addItem(
                f"{b.bank_name} — {b.account_label} ({b.starting_number}–{b.ending_number}, {b.remaining_leaves} left)",
                b.id,
            )
        if record and record.cheque_book_id is not None:
            idx = self.book_combo.findData(record.cheque_book_id)
            if idx >= 0:
                self.book_combo.setCurrentIndex(idx)
        self.book_combo.currentIndexChanged.connect(lambda _i: self._suggest_next_no(books))
        form.addRow("Cheque Book", self.book_combo)

        self.number_input = QLineEdit(record.cheque_number if record else "")
        self.number_input.setPlaceholderText("e.g. 000101")
        if record is not None:
            self.number_input.setReadOnly(True)
        form.addRow("Cheque Number *", self.number_input)

        self.date_input = QDateEdit()
        self.date_input.setCalendarPopup(True)
        self.date_input.setDisplayFormat("dd-MM-yyyy")
        self.date_input.setDate(
            QDate.fromString(record.cheque_date, "yyyy-MM-dd") if record else QDate.currentDate()
        )
        form.addRow("Cheque Date *", self.date_input)

        self.category_combo = QComboBox()
        for code, lbl in CHEQUE_CATEGORIES:
            self.category_combo.addItem(lbl, code)
        if record:
            idx = self.category_combo.findData(record.cheque_category)
            if idx >= 0:
                self.category_combo.setCurrentIndex(idx)
        self.category_combo.currentIndexChanged.connect(self._on_category_changed)
        form.addRow("Category *", self.category_combo)

        self.payee_input = QLineEdit(record.payee_name if record else "")
        self.payee_input.setPlaceholderText("Payee / institution name")
        form.addRow("Payee Name *", self.payee_input)

        self.amount_input = QLineEdit(f"{record.amount_paise / 100:.2f}" if record else "")
        self.amount_input.setPlaceholderText("e.g. 5000.00")
        self.amount_input.textChanged.connect(self._update_words)
        form.addRow("Amount (₹) *", self.amount_input)

        self.words_label = QLabel("Rupees Zero Only")
        self.words_label.setProperty("class", "infoBanner")
        self.words_label.setWordWrap(True)
        form.addRow("In Words", self.words_label)

        self.crossing_check = QCheckBox("Account Payee Crossing (optional — not forced for Self/Member)")
        self.crossing_check.setChecked(record.crossing_enabled if record else True)
        form.addRow("Crossing", self.crossing_check)

        self.bank_input = QLineEdit(record.bank_name if record else "")
        self.account_input = QLineEdit(record.account_label if record else "")
        form.addRow("Bank Name", self.bank_input)
        form.addRow("Account Label", self.account_input)

        self.student_combo = QComboBox()
        self.student_combo.setEditable(True)
        self.student_combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.student_combo.addItem("-- Select Student (optional) --", None)
        if student_service is not None:
            for s in student_service.list_students():
                self.student_combo.addItem(f"{s.student_name} ({s.student_code}) - {s.class_year}", s)
        self.student_combo.currentIndexChanged.connect(self._on_student_selected)
        if not read_only and student_service is not None:
            form.addRow("Search Student", self.student_combo)

        self.student_input = QLineEdit(record.student_name if record else "")
        self.class_input = QLineEdit(record.class_name if record else "")
        self.fee_term_input = QLineEdit(record.fee_term if record else "")
        form.addRow("Student Name", self.student_input)
        form.addRow("Class", self.class_input)
        form.addRow("Fee Term", self.fee_term_input)

        self.voucher_ref_input = QLineEdit(record.voucher_ref if record else "")
        self.voucher_ref_input.setPlaceholderText("Optional voucher reference (Phase 7 integration)")
        form.addRow("Voucher Ref", self.voucher_ref_input)

        self.remarks_input = QTextEdit(record.remarks if record else "")
        self.remarks_input.setFixedHeight(50)
        form.addRow("Remarks", self.remarks_input)
        layout.addLayout(form)

        if read_only:
            for w in (
                self.book_combo,
                self.number_input,
                self.date_input,
                self.category_combo,
                self.payee_input,
                self.amount_input,
                self.crossing_check,
                self.bank_input,
                self.account_input,
                self.student_input,
                self.class_input,
                self.fee_term_input,
                self.voucher_ref_input,
                self.remarks_input,
            ):
                w.setEnabled(False)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Close" if read_only else "Cancel")
        cancel_btn.setProperty("class", "secondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        btns.addWidget(cancel_btn)
        if not read_only:
            save_btn = QPushButton("Save Cheque")
            save_btn.setProperty("class", "primaryBtn")
            save_btn.clicked.connect(self.accept)
            btns.addWidget(save_btn)
        layout.addLayout(btns)

        self._update_words()
        if not read_only:
            self._sync_scholarship_fields()

    def _suggest_next_no(self, books: list[ChequeBookRecord]) -> None:
        if self.record is not None:
            return
        bid = self.book_combo.currentData()
        if bid is None:
            return
        b = next((x for x in books if x.id == int(bid)), None)
        if b is not None:
            if not self.number_input.text().strip():
                self.number_input.setText(b.next_number)
            if not self.bank_input.text().strip():
                self.bank_input.setText(b.bank_name)
            if not self.account_input.text().strip():
                self.account_input.setText(b.account_label)

    def _on_category_changed(self) -> None:
        if self.record is None:
            cat = str(self.category_combo.currentData())
            self.crossing_check.setChecked(default_crossing_for_category(cat))
        self._sync_scholarship_fields()

    def _sync_scholarship_fields(self) -> None:
        cat = str(self.category_combo.currentData())
        is_sch = cat in SCHOLARSHIP_CATEGORIES
        self.student_input.setEnabled(is_sch)
        self.class_input.setEnabled(is_sch)
        self.fee_term_input.setEnabled(is_sch)

    def _update_words(self) -> None:
        raw = self.amount_input.text().strip()
        if not raw:
            self.words_label.setText("Enter an amount to preview in words")
            return
        try:
            self.words_label.setText(amount_to_words(raw))
        except ValueError:
            self.words_label.setText("Enter a valid positive number")

    def _on_student_selected(self) -> None:
        s = self.student_combo.currentData()
        if s is None:
            return
        self.student_input.setText(s.student_name)
        self.class_input.setText(s.class_year)
        if not self.payee_input.text().strip():
            self.payee_input.setText(s.cheque_payee_name or s.student_name)
        if not self.remarks_input.toPlainText().strip():
            self.remarks_input.setPlainText(
                f"Educational assistance for {s.student_name} ({s.class_year}, {s.school_college}, AY {s.academic_year})"
            )

    def values(self) -> dict[str, object]:
        return {
            "cheque_book_id": self.book_combo.currentData(),
            "cheque_number": self.number_input.text().strip(),
            "cheque_date": self.date_input.date().toString("yyyy-MM-dd"),
            "cheque_category": str(self.category_combo.currentData()),
            "payee_name": self.payee_input.text().strip(),
            "amount_raw": self.amount_input.text().strip(),
            "crossing_enabled": self.crossing_check.isChecked(),
            "bank_name": self.bank_input.text().strip(),
            "account_label": self.account_input.text().strip(),
            "student_name": self.student_input.text().strip(),
            "class_name": self.class_input.text().strip(),
            "fee_term": self.fee_term_input.text().strip(),
            "voucher_ref": self.voucher_ref_input.text().strip(),
            "remarks": self.remarks_input.toPlainText().strip(),
        }


class ChequePrintDialog(QDialog):
    """Separate Front / Reverse cheque printing dialog (213.5 × 94 mm) with guided manual re-feed."""

    def __init__(
        self,
        *,
        cheque: ChequeRecord,
        side: str,  # 'front' | 'back'
        actor: AuthenticatedUser,
        cheque_service: ChequeService,
        template_service: TemplateService,
        profile_service: PrinterProfileService,
        print_service: PrintService,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.cheque = cheque
        self.side = side
        self.actor = actor
        self.cheque_service = cheque_service
        self.template_service = template_service
        self.profile_service = profile_service
        self.print_service = print_service
        self.template_type = "cheque_front" if side == "front" else "cheque_back"
        self.print_count = cheque.print_count_front if side == "front" else cheque.print_count_back

        side_title = "Front" if side == "front" else "Reverse / Back"
        self.setWindowTitle(f"Print Cheque {side_title} — #{cheque.cheque_number} ({cheque.payee_name})")
        self.setModal(True)
        self.resize(840, 600)

        layout = QVBoxLayout(self)
        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel(f"{side_title} Template:"))
        self.template_combo = QComboBox()
        templates = self.template_service.list_templates(
            actor, template_type=self.template_type, include_archived=False
        )
        for t in templates:
            tag = " [ACTIVE]" if t.is_active else ""
            self.template_combo.addItem(f"{t.template_name} v{t.version_number} ({t.status}){tag}", t.id)
        if not templates:
            self.template_combo.addItem(f"(No Cheque {side_title} template configured)", None)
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

        if side == "back":
            refeed = QLabel(
                "MANUAL RE-FEED GUIDE: Do not assume automatic duplex. After printing the front side, "
                "flip/rotate the cheque leaf according to your printer's manual-feed tray instructions, "
                "verify orientation on sacrificial plain paper (213.5 × 94 mm), then print reverse."
            )
            refeed.setProperty("class", "infoBanner")
            refeed.setWordWrap(True)
            layout.addWidget(refeed)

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
            f"Reprint {side_title}" if self.print_count > 0 else f"Production Print {side_title}"
        )
        self.prod_btn.setProperty("class", "primaryBtn")
        self.prod_btn.clicked.connect(lambda: self._do_print(mode="production"))
        btns.addWidget(close_btn)
        btns.addStretch()
        btns.addWidget(test_btn)
        btns.addWidget(self.prod_btn)
        layout.addLayout(btns)

        self._render_preview()

    def _field_data(self) -> dict[str, str]:
        return (
            build_cheque_front_field_data(self.cheque)
            if self.side == "front"
            else build_cheque_back_field_data(self.cheque)
        )

    def _render_preview(self) -> None:
        tid = self.template_combo.currentData()
        if tid is None:
            self.preview_viewport.set_message(
                f"No Cheque {self.side.title()} template exists yet. Create & approve one in Print Designer (213.5 × 94 mm)."
            )
            self.prod_btn.setEnabled(False)
            return
        t = self.template_service.get_template(self.actor, int(tid))
        pid = self.printer_combo.currentData()
        ox, oy = (
            self.profile_service.compute_total_offset(int(pid), self.template_type)
            if pid is not None
            else (0.0, 0.0)
        )
        a4_align = self.profile_service.get_a4_alignment(int(pid), self.template_type) if pid is not None else None
        canvas_w_mm = 297.0 if (a4_align and a4_align.paper_mode.lower() in ("a4", "letter")) else t.width_mm
        canvas_h_mm = 210.0 if (a4_align and a4_align.paper_mode.lower() in ("a4", "letter")) else t.height_mm
        dpi = 120.0
        img = QImage(
            max(200, int(canvas_w_mm * dpi / 25.4)),
            max(100, int(canvas_h_mm * dpi / 25.4)),
            QImage.Format.Format_ARGB32,
        )
        img.fill(Qt.GlobalColor.white)
        painter = QPainter(img)
        render_template_to_painter(
            painter,
            t,
            self._field_data(),
            offset_x_mm=ox,
            offset_y_mm=oy,
            dpi_x=dpi,
            dpi_y=dpi,
            context={
                "document_category": self.template_type,
                "crossing_enabled": self.cheque.crossing_enabled,
                "is_institution": self.cheque.is_scholarship_related,
            },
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
            self.profile_service.compute_total_offset(prof.id, self.template_type)
            if prof is not None
            else (0.0, 0.0)
        )
        is_reprint = mode == "production" and self.print_count > 0
        reason = ""
        if mode == "production":
            if self.side == "front":
                try:
                    parse_cheque_date(self.cheque.cheque_date)
                except ValueError as exc:
                    QMessageBox.warning(
                        self,
                        "Invalid Cheque Date",
                        f"Cannot print cheque: {exc}",
                    )
                    return
            if prof is None:
                QMessageBox.warning(self, "Printer Required", "Configure and select a printer profile first.")
                return
            if is_reprint:
                reason, ok = QInputDialog.getText(
                    self, "Reprint Reason Required", f"Enter reason for reprinting cheque #{self.cheque.cheque_number} ({self.side}):"
                )
                if not ok:
                    return
            try:
                self.print_service.validate_production_print(
                    self.actor,
                    t,
                    document_category=self.template_type,
                    is_reprint=is_reprint,
                    reprint_reason=reason,
                )
            except (PermissionDeniedError, PrintSafetyError) as exc:
                QMessageBox.warning(self, "Print Blocked", str(exc))
                return

        a4_align = (
            self.profile_service.get_a4_alignment(prof.id, self.template_type)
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
                document_type=self.template_type,
                document_id=self.cheque.id,
                document_category=self.template_type,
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
                self._field_data(),
                offset_x_mm=ox,
                offset_y_mm=oy,
                dpi_x=effective.dpi_x,
                dpi_y=effective.dpi_y,
                context={
                    "document_category": self.template_type,
                    "crossing_enabled": self.cheque.crossing_enabled,
                    "is_institution": self.cheque.is_scholarship_related,
                },
                include_scan=False,
                is_test_print=(mode == "test"),
                use_sample_fallback=False,
                a4_alignment=a4_align,
            )
        finally:
            painter.end()

        self.print_service.record_print_job(
            self.actor,
            document_type=self.template_type,
            document_id=self.cheque.id,
            document_category=self.template_type,
            template=t,
            printer_profile_id=prof.id if prof else None,
            printer_name=printer.printerName(),
            print_mode=mode,
            outcome="submitted",
            is_reprint=is_reprint,
            reprint_reason=reason,
            status_note="Submitted to Windows spooler — verify physical cheque output.",
        )
        if mode == "production":
            self.cheque_service.mark_cheque_printed(
                self.actor,
                self.cheque.id,
                side=self.side,
                is_reprint=is_reprint,
                reprint_reason=reason,
            )
        QMessageBox.information(
            self,
            "Submitted to Printer",
            "Print job submitted to spooler. Verify physical output on paper before issuing.",
        )
        self.accept()


class ChequesPage(QWidget):
    """Complete Phase 6 Cheque Management module."""

    def __init__(
        self,
        *,
        cheque_service: ChequeService,
        template_service: TemplateService,
        profile_service: PrinterProfileService,
        print_service: PrintService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        financial_integration=None,
        student_service=None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        self.cheque_service = cheque_service
        self.template_service = template_service
        self.profile_service = profile_service
        self.print_service = print_service
        self._get_current_user = get_current_user
        self.financial_integration = financial_integration
        self.student_service = student_service

        self._cheques_cache: list[ChequeRecord] = []
        self._books_cache: list[ChequeBookRecord] = []
        self._csv_preview: CsvPreview | None = None
        self._staged_rows: list[StagedChequeRow] = []
        self._mapping_combos: dict[str, QComboBox] = {}

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_cheques_tab(), "Cheques & Dashboard")
        self.tabs.addTab(self._build_books_tab(), "Cheque Books")
        self.tabs.addTab(self._build_import_tab(), "Import Scholarship CSV")
        self.tabs.addTab(self._build_history_tab(), "Print History")
        root.addWidget(self.tabs, 1)

    def refresh_all(self) -> None:
        user = self._get_current_user()
        if user is None or not user.has_permission(PERM_DATA_READ):
            return
        can_write = user.has_permission(PERM_DATA_WRITE)
        for b in (self.new_btn, self.edit_btn, self.ready_btn, self.cancel_btn, self.add_book_btn, self.csv_sel_btn):
            b.setEnabled(can_write)
        self.delete_btn.setEnabled(user.has_permission(PERM_CHEQUES_DELETE))
        self._refresh_dashboard_and_list(user)
        self._refresh_books(user)
        self._refresh_import_history(user)
        self._refresh_print_history(user)

    # ------------------------------------------------------------------
    # Tab 1: Cheques List & Dashboard
    # ------------------------------------------------------------------
    def _build_cheques_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        cards = QGridLayout()
        c1, self.c_total, self.c_total_amt = _stat_card("Total Cheques", "0", "₹0.00")
        c2, self.c_draft, self.c_ready = _stat_card("Draft / Ready", "0", "0 ready")
        c3, self.c_printed, self.c_cancelled = _stat_card("Printed / Cancelled", "0", "0 cancelled")
        cards.addWidget(c1, 0, 0)
        cards.addWidget(c2, 0, 1)
        cards.addWidget(c3, 0, 2)
        layout.addLayout(cards)

        self.low_leaf_banner = QLabel("")
        self.low_leaf_banner.setProperty("class", "errorBanner")
        self.low_leaf_banner.setWordWrap(True)
        self.low_leaf_banner.hide()
        layout.addWidget(self.low_leaf_banner)

        filters = QHBoxLayout()
        self.search_input = QLineEdit()
        self.search_input.setPlaceholderText("Search cheque no, payee, student, remarks...")
        self.search_input.returnPressed.connect(lambda: self._refresh_dashboard_and_list(self._get_current_user()))
        filters.addWidget(self.search_input, 1)
        self.cat_filter = QComboBox()
        self.cat_filter.addItem("All Categories", None)
        for code, lbl in CHEQUE_CATEGORIES:
            self.cat_filter.addItem(lbl, code)
        filters.addWidget(self.cat_filter)
        self.bank_filter = QLineEdit()
        self.bank_filter.setPlaceholderText("Bank filter")
        self.bank_filter.setFixedWidth(130)
        filters.addWidget(self.bank_filter)
        self.status_filter = QComboBox()
        self.status_filter.addItem("All Status", None)
        for st in CHEQUE_LIFECYCLE_STATUSES:
            self.status_filter.addItem(st.title(), st)
        filters.addWidget(self.status_filter)
        f_btn = QPushButton("Filter")
        f_btn.setProperty("class", "secondaryBtn")
        f_btn.clicked.connect(lambda: self._refresh_dashboard_and_list(self._get_current_user()))
        filters.addWidget(f_btn)
        layout.addLayout(filters)

        bar = QHBoxLayout()
        self.new_btn = QPushButton("+ New Cheque")
        self.new_btn.setProperty("class", "primaryBtn")
        self.new_btn.clicked.connect(self._new_cheque)
        self.view_btn = QPushButton("View")
        self.view_btn.setProperty("class", "secondaryBtn")
        self.view_btn.clicked.connect(lambda: self._edit_selected(read_only=True))
        self.edit_btn = QPushButton("Edit")
        self.edit_btn.setProperty("class", "secondaryBtn")
        self.edit_btn.clicked.connect(lambda: self._edit_selected(read_only=False))
        self.ready_btn = QPushButton("Mark Ready")
        self.ready_btn.setProperty("class", "secondaryBtn")
        self.ready_btn.clicked.connect(self._mark_ready)
        self.issue_btn = QPushButton("Mark Issued")
        self.issue_btn.setProperty("class", "secondaryBtn")
        self.issue_btn.clicked.connect(self._mark_issued)
        self.clear_btn = QPushButton("Mark Cleared")
        self.clear_btn.setProperty("class", "secondaryBtn")
        self.clear_btn.clicked.connect(self._mark_cleared)
        self.print_front_btn = QPushButton("Print Front")
        self.print_front_btn.setProperty("class", "secondaryBtn")
        self.print_front_btn.clicked.connect(lambda: self._print_selected("front"))
        self.print_back_btn = QPushButton("Print Reverse")
        self.print_back_btn.setProperty("class", "secondaryBtn")
        self.print_back_btn.clicked.connect(lambda: self._print_selected("back"))
        self.cancel_btn = QPushButton("Cancel Cheque")
        self.cancel_btn.setProperty("class", "dangerBtn")
        self.cancel_btn.clicked.connect(self._cancel_selected)
        self.delete_btn = QPushButton("Delete Cheque")
        self.delete_btn.setProperty("class", "dangerBtn")
        self.delete_btn.clicked.connect(self._delete_selected)
        for b in (
            self.new_btn,
            self.view_btn,
            self.edit_btn,
            self.ready_btn,
            self.issue_btn,
            self.clear_btn,
            self.print_front_btn,
            self.print_back_btn,
            self.cancel_btn,
            self.delete_btn,
        ):
            bar.addWidget(b)
        bar.addStretch()
        layout.addLayout(bar)

        self.cheques_table = QTableWidget(0, 9)
        self.cheques_table.setHorizontalHeaderLabels(
            ["", "Cheque No", "Date", "Payee", "Amount", "Category", "Crossing", "Bank", "Status"]
        )
        self.cheques_table.setColumnWidth(0, 32)
        self.cheques_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.cheques_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.cheques_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cheques_table.setAlternatingRowColors(True)
        self.cheques_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.cheques_table.horizontalHeader().setStretchLastSection(True)
        bulk_bar, _ = build_bulk_bar(
            self.cheques_table,
            [
                ("Bulk Clear", "secondaryBtn", lambda: self._bulk_cheque_action("clear")),
                ("Bulk Cancel", "secondaryBtn", lambda: self._bulk_cheque_action("cancel")),
                ("Bulk Delete Eligible", "dangerBtn", lambda: self._bulk_cheque_action("delete")),
            ],
            parent=w,
        )
        layout.addWidget(bulk_bar)
        layout.addWidget(self.cheques_table, 1)
        return w

    def _bulk_cheque_action(self, action: str) -> None:
        user = self._get_current_user()
        ids = get_checked_ids(self.cheques_table)
        if user is None or not confirm_bulk_action(self, f"Bulk {action.title()} Cheques", ids):
            return
        reason = ""
        cleared_date = ""
        if action == "cancel":
            reason, ok = QInputDialog.getText(self, "Bulk Cancel Cheques", "Cancellation reason:")
            if not ok or not reason.strip():
                return
        elif action == "clear":
            cleared_date, ok = QInputDialog.getText(
                self, "Bulk Clear Cheques", "Clearance date (YYYY-MM-DD):", text=date.today().isoformat()
            )
            if not ok or not cleared_date.strip():
                return
        res = BulkResult()
        for cid in ids:
            try:
                if action == "sign" and self.financial_integration is not None:
                    self.financial_integration.set_cheque_signed_bulk(user, cheque_ids=[cid], is_signed=True)
                elif action == "unsign" and self.financial_integration is not None:
                    self.financial_integration.set_cheque_signed_bulk(user, cheque_ids=[cid], is_signed=False)
                elif action == "clear" and self.financial_integration is not None:
                    self.financial_integration.mark_cheque_cleared(user, cheque_id=cid, cleared_date=cleared_date.strip())
                elif action == "cancel":
                    self.cheque_service.cancel_cheque(user, cid, reason=reason.strip())
                elif action == "delete":
                    self.cheque_service.delete_cheque(user, cid, reason="Bulk delete eligible")
                res.succeeded += 1
            except ChequeError as exc:
                res.skipped += 1
                res.messages.append(f"#{cid}: {exc}")
            except PermissionDeniedError as exc:
                res.failed += 1
                res.messages.append(f"#{cid}: {exc}")
        self.refresh_all()
        show_bulk_summary(self, f"Bulk {action.title()} Cheques", res)

    def _refresh_dashboard_and_list(self, user: AuthenticatedUser | None) -> None:
        if user is None:
            return
        stats = self.cheque_service.get_dashboard_stats(user)
        self.c_total.setText(str(stats.total_count))
        self.c_total_amt.setText(format_paise_indian(stats.total_amount_paise))
        self.c_draft.setText(f"{stats.draft_count} Draft")
        self.c_ready.setText(f"{stats.ready_count} ready")
        self.c_printed.setText(f"{stats.printed_count} Printed")
        self.c_cancelled.setText(f"{stats.cancelled_count} cancelled")
        if stats.low_leaf_books:
            names = ", ".join(f"{b.bank_name} ({b.remaining_leaves} left)" for b in stats.low_leaf_books)
            self.low_leaf_banner.setText(f"Low cheque leaves warning: {names}")
            self.low_leaf_banner.show()
        else:
            self.low_leaf_banner.hide()

        self._cheques_cache = self.cheque_service.search_cheques(
            user,
            query=self.search_input.text(),
            category=self.cat_filter.currentData(),
            bank_name=self.bank_filter.text(),
            lifecycle_status=self.status_filter.currentData(),
        )
        self.cheques_table.setRowCount(len(self._cheques_cache))
        for i, c in enumerate(self._cheques_cache):
            self.cheques_table.setItem(i, 0, make_checkbox_item(c.id))
            self.cheques_table.setItem(i, 1, QTableWidgetItem(c.cheque_number))
            self.cheques_table.setItem(i, 2, QTableWidgetItem(c.cheque_date))
            self.cheques_table.setItem(i, 3, QTableWidgetItem(c.payee_name))
            self.cheques_table.setItem(i, 4, QTableWidgetItem(c.amount_display))
            self.cheques_table.setItem(i, 5, QTableWidgetItem(c.category_display))
            self.cheques_table.setItem(i, 6, QTableWidgetItem("A/C Payee" if c.crossing_enabled else "Open"))
            self.cheques_table.setItem(i, 7, QTableWidgetItem(c.bank_name))
            self.cheques_table.setItem(i, 8, QTableWidgetItem(c.lifecycle_status.title()))

    def _selected_cheque(self) -> ChequeRecord | None:
        row = self.cheques_table.currentRow()
        if 0 <= row < len(self._cheques_cache):
            return self._cheques_cache[row]
        QMessageBox.information(self, "Select Cheque", "Please select a cheque record first.")
        return None

    def _new_cheque(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        dlg = ChequeFormDialog(books=self._books_cache, student_service=self.student_service, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        v = dlg.values()
        try:
            paise = rupees_to_paise(str(v["amount_raw"]))
            self.cheque_service.create_cheque(
                user,
                cheque_book_id=v["cheque_book_id"],
                cheque_number=str(v["cheque_number"]),
                cheque_date=str(v["cheque_date"]),
                payee_name=str(v["payee_name"]),
                amount_paise=paise,
                cheque_category=str(v["cheque_category"]),
                crossing_enabled=bool(v["crossing_enabled"]),
                bank_name=str(v["bank_name"]),
                account_label=str(v["account_label"]),
                student_name=str(v["student_name"]),
                class_name=str(v["class_name"]),
                fee_term=str(v["fee_term"]),
                remarks=str(v["remarks"]),
                voucher_ref=str(v["voucher_ref"]),
            )
            self.refresh_all()
        except (PermissionDeniedError, ChequeError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Save Cheque", str(exc))

    def _edit_selected(self, *, read_only: bool) -> None:
        user = self._get_current_user()
        rec = self._selected_cheque()
        if user is None or rec is None:
            return
        dlg = ChequeFormDialog(books=self._books_cache, record=rec, read_only=read_only, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted or read_only:
            return
        v = dlg.values()
        try:
            paise = rupees_to_paise(str(v["amount_raw"]))
            self.cheque_service.update_cheque(
                user,
                rec.id,
                cheque_date=str(v["cheque_date"]),
                payee_name=str(v["payee_name"]),
                amount_paise=paise,
                cheque_category=str(v["cheque_category"]),
                crossing_enabled=bool(v["crossing_enabled"]),
                bank_name=str(v["bank_name"]),
                account_label=str(v["account_label"]),
                student_name=str(v["student_name"]),
                class_name=str(v["class_name"]),
                fee_term=str(v["fee_term"]),
                remarks=str(v["remarks"]),
                voucher_ref=str(v["voucher_ref"]),
            )
            self.refresh_all()
        except (PermissionDeniedError, ChequeError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Update Cheque", str(exc))

    def _confirm_status_change(self, *, title: str, message: str) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle(title)
        box.setText(message)
        confirm_btn = box.addButton("Confirm", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.exec()
        return box.clickedButton() == confirm_btn

    def _mark_ready(self) -> None:
        user = self._get_current_user()
        rec = self._selected_cheque()
        if user is None or rec is None:
            return
        amt = format_paise_indian(rec.amount_paise)
        msg = (
            f"Mark cheque {rec.cheque_number} as Ready?\n\n"
            f"Cheque Number: {rec.cheque_number}\n"
            f"Payee: {rec.payee_name}\n"
            f"Amount: {amt}\n\n"
            "Note: Marking this cheque as Ready does NOT mean the cheque has been issued."
        )
        if not self._confirm_status_change(title="Confirm Mark as Ready", message=msg):
            return
        try:
            self.cheque_service.set_lifecycle_status(user, rec.id, "ready")
            self.refresh_all()
        except (PermissionDeniedError, ChequeError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Update Cheque", str(exc))

    def _mark_issued(self) -> None:
        user = self._get_current_user()
        rec = self._selected_cheque()
        if user is None or rec is None:
            return
        if rec.status == "issued" or rec.lifecycle_status == "issued":
            QMessageBox.information(
                self,
                "Already Issued",
                f"Cheque {rec.cheque_number} is already marked as Issued.",
            )
            return
        amt = format_paise_indian(rec.amount_paise)
        bank_info = " / ".join(p for p in (rec.bank_name, rec.account_label) if p) or "—"
        msg = (
            f"Mark cheque {rec.cheque_number} as Issued?\n\n"
            f"Cheque Number: {rec.cheque_number}\n"
            f"Payee: {rec.payee_name}\n"
            f"Amount: {amt}\n"
            f"Bank / Account: {bank_info}\n\n"
            "Note: Issuing this cheque consumes one cheque-book leaf."
        )
        if not self._confirm_status_change(title="Confirm Mark as Issued", message=msg):
            return
        try:
            self.cheque_service.set_lifecycle_status(user, rec.id, "issued")
            self.refresh_all()
        except (PermissionDeniedError, ChequeError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Update Cheque", str(exc))

    def _mark_cleared(self) -> None:
        user = self._get_current_user()
        rec = self._selected_cheque()
        if user is None or rec is None or self.financial_integration is None:
            return
        cleared_date, ok = QInputDialog.getText(
            self,
            "Mark Cheque Cleared",
            f"Enter clearance date (YYYY-MM-DD) for cheque {rec.cheque_number}:",
            text=date.today().isoformat(),
        )
        if not ok or not cleared_date.strip():
            return
        try:
            self.financial_integration.mark_cheque_cleared(user, cheque_id=rec.id, cleared_date=cleared_date.strip())
            self.refresh_all()
        except (PermissionDeniedError, ChequeError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Mark Cleared", str(exc))

    def _set_signed(self, is_signed: bool) -> None:
        user = self._get_current_user()
        rec = self._selected_cheque()
        if user is None or rec is None or self.financial_integration is None:
            return
        try:
            self.financial_integration.set_cheque_signed_bulk(user, cheque_ids=[rec.id], is_signed=is_signed)
            self.refresh_all()
        except (PermissionDeniedError, ChequeError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Update Signed Status", str(exc))

    def _print_selected(self, side: str) -> None:
        user = self._get_current_user()
        rec = self._selected_cheque()
        if user is None or rec is None:
            return
        if rec.lifecycle_status == "cancelled":
            QMessageBox.warning(self, "Cancelled", "Cannot print a cancelled cheque.")
            return
        if not user.has_permission(PERM_PRINT_EXECUTE):
            QMessageBox.warning(self, "Permission Denied", "You do not have print permission.")
            return
        dlg = ChequePrintDialog(
            cheque=rec,
            side=side,
            actor=user,
            cheque_service=self.cheque_service,
            template_service=self.template_service,
            profile_service=self.profile_service,
            print_service=self.print_service,
            parent=self,
        )
        dlg.exec()
        self.refresh_all()

    def _cancel_selected(self) -> None:
        user = self._get_current_user()
        rec = self._selected_cheque()
        if user is None or rec is None:
            return
        if rec.cleared_date:
            QMessageBox.warning(
                self,
                "Cleared Cheque",
                "Cleared cheques cannot be cancelled directly. Use a proper correction/BR workflow.",
            )
            return
        reason, ok = QInputDialog.getText(
            self, "Cancel Cheque", f"Enter cancellation reason for cheque #{rec.cheque_number}:"
        )
        if not ok or not reason.strip():
            return
        if rec.lifecycle_status == "issued":
            if rec.cheque_category == "self":
                effect = "Issued Self-Cheque (Contra): Reverses both bank debit and cash credit."
            else:
                effect = "Issued Uncleared Cheque: Reverses existing bank deduction."
        else:
            effect = "Unissued Cheque: No bank deduction or credit."
        reply = QMessageBox.question(
            self,
            "Confirm Cheque Cancellation",
            f"Cheque No: {rec.cheque_number}\n"
            f"Payee: {rec.payee_name}\n"
            f"Amount: {rec.amount_display}\n"
            f"Reason: {reason.strip()}\n"
            f"Accounting Effect: {effect}\n\n"
            "Proceed with cancellation?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        try:
            self.cheque_service.cancel_cheque(user, rec.id, reason=reason)
            self.refresh_all()
        except (PermissionDeniedError, ChequeError) as exc:
            QMessageBox.warning(self, "Could Not Cancel Cheque", str(exc))

    def _delete_selected(self) -> None:
        user = self._get_current_user()
        rec = self._selected_cheque()
        if user is None or rec is None:
            return
        reply = QMessageBox.warning(
            self,
            "Confirm Permanent Deletion",
            f"Permanently delete cheque?\n\n"
            f"Cheque No: {rec.cheque_number}\n"
            f"Payee: {rec.payee_name}\n"
            f"Amount: {rec.amount_display}\n"
            f"Date: {rec.cheque_date}\n\n"
            "Only never-printed, unlinked cheques can be permanently deleted. "
            "Printed or linked cheques must be Cancelled instead.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        reason, ok = QInputDialog.getText(
            self,
            "Deletion Reason Required",
            f"Enter reason for permanently deleting cheque #{rec.cheque_number}:",
        )
        if not ok:
            return
        try:
            self.cheque_service.delete_cheque(user, rec.id, reason=reason)
            self.refresh_all()
            QMessageBox.information(self, "Cheque Deleted", f"Cheque #{rec.cheque_number} permanently deleted and logged.")
        except (PermissionDeniedError, ChequeError) as exc:
            QMessageBox.warning(self, "Deletion Blocked", str(exc))

    # ------------------------------------------------------------------
    # Tab 2: Cheque Books
    # ------------------------------------------------------------------
    def _build_books_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        bar = QHBoxLayout()
        self.add_book_btn = QPushButton("+ Add Cheque Book")
        self.add_book_btn.setProperty("class", "primaryBtn")
        self.add_book_btn.clicked.connect(self._add_book)
        bar.addWidget(self.add_book_btn)
        bar.addStretch()
        layout.addLayout(bar)

        self.books_table = QTableWidget(0, 8)
        self.books_table.setHorizontalHeaderLabels(
            ["Bank", "Account", "Start", "End", "Next No", "Used / Cancelled", "Remaining", "Status"]
        )
        self.books_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.books_table.setAlternatingRowColors(True)
        self.books_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.books_table, 1)
        return w

    def _refresh_books(self, user: AuthenticatedUser) -> None:
        self._books_cache = self.cheque_service.list_cheque_books(user)
        self.books_table.setRowCount(len(self._books_cache))
        for i, b in enumerate(self._books_cache):
            self.books_table.setItem(i, 0, QTableWidgetItem(b.bank_name))
            self.books_table.setItem(i, 1, QTableWidgetItem(b.account_label))
            self.books_table.setItem(i, 2, QTableWidgetItem(b.starting_number))
            self.books_table.setItem(i, 3, QTableWidgetItem(b.ending_number))
            self.books_table.setItem(i, 4, QTableWidgetItem(b.next_number))
            self.books_table.setItem(i, 5, QTableWidgetItem(f"{b.used_leaves} / {b.cancelled_leaves}"))
            rem_item = QTableWidgetItem(f"{b.remaining_leaves}" + (" (LOW)" if b.is_low_leaves else ""))
            if b.is_low_leaves:
                rem_item.setForeground(QColor("#dc2626"))
            self.books_table.setItem(i, 6, rem_item)
            self.books_table.setItem(i, 7, QTableWidgetItem(b.status.title()))

    def _add_book(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        dlg = QDialog(self)
        dlg.setWindowTitle("Add Cheque Book")
        dlg.setFixedWidth(400)
        form = QFormLayout(dlg)
        bank = QLineEdit()
        acct = QLineEdit()
        start = QLineEdit()
        end = QLineEdit()
        thresh = QSpinBox()
        thresh.setRange(1, 50)
        thresh.setValue(5)
        form.addRow("Bank Name *", bank)
        form.addRow("Account Label", acct)
        form.addRow("Starting Number *", start)
        form.addRow("Ending Number *", end)
        form.addRow("Low Leaf Warning", thresh)
        btns = QHBoxLayout()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.clicked.connect(dlg.reject)
        ok_btn = QPushButton("Create")
        ok_btn.setProperty("class", "primaryBtn")
        ok_btn.clicked.connect(dlg.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(ok_btn)
        form.addRow(btns)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.cheque_service.create_cheque_book(
                user,
                bank_name=bank.text(),
                account_label=acct.text(),
                starting_number=start.text(),
                ending_number=end.text(),
                low_leaf_threshold=thresh.value(),
            )
            self.refresh_all()
        except (PermissionDeniedError, ChequeError) as exc:
            QMessageBox.warning(self, "Error", str(exc))

    # ------------------------------------------------------------------
    # Tab 3: Scholarship CSV Import
    # ------------------------------------------------------------------
    def _build_import_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(8)

        top = QHBoxLayout()
        self.csv_sel_btn = QPushButton("1. Select CSV...")
        self.csv_sel_btn.setProperty("class", "secondaryBtn")
        self.csv_sel_btn.clicked.connect(self._select_csv)
        self.csv_lbl = QLabel("No CSV loaded")
        self.csv_val_btn = QPushButton("2. Validate")
        self.csv_val_btn.setProperty("class", "secondaryBtn")
        self.csv_val_btn.setEnabled(False)
        self.csv_val_btn.clicked.connect(self._validate_csv)
        self.csv_commit_btn = QPushButton("3. Import")
        self.csv_commit_btn.setProperty("class", "primaryBtn")
        self.csv_commit_btn.setEnabled(False)
        self.csv_commit_btn.clicked.connect(self._commit_csv)
        top.addWidget(self.csv_sel_btn)
        top.addWidget(self.csv_lbl, 1)
        top.addWidget(self.csv_val_btn)
        top.addWidget(self.csv_commit_btn)
        layout.addLayout(top)

        map_card = QFrame()
        map_card.setProperty("class", "card")
        grid = QGridLayout(map_card)
        for i, (key, lbl) in enumerate(CHEQUE_IMPORT_TARGET_FIELDS):
            cb = QComboBox()
            cb.addItem("(Skip)", "")
            self._mapping_combos[key] = cb
            r, c = divmod(i, 3)
            grid.addWidget(QLabel(lbl), r, c * 2)
            grid.addWidget(cb, r, c * 2 + 1)
        layout.addWidget(map_card)

        self.staging_table = QTableWidget(0, 7)
        self.staging_table.setHorizontalHeaderLabels(
            ["Exclude", "Row", "Status", "Cheque No", "Payee", "Amount", "Message"]
        )
        self.staging_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.staging_table, 1)

        self.imp_hist_table = QTableWidget(0, 5)
        self.imp_hist_table.setHorizontalHeaderLabels(["Date", "File", "Total", "Imported", "Duplicates"])
        self.imp_hist_table.setMaximumHeight(140)
        self.imp_hist_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.imp_hist_table)

        scroll.setWidget(w)
        return scroll

    def _select_csv(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self, "Select Scholarship Cheques CSV", str(Path.home()), "CSV Files (*.csv)"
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
        self.csv_lbl.setText(f"{preview.file_name} ({preview.total_rows} rows)")
        suggested = guess_cheque_column_mapping(preview.headers)
        for key, cb in self._mapping_combos.items():
            cb.clear()
            cb.addItem("(Skip)", "")
            for h in preview.headers:
                cb.addItem(h, h)
            if key in suggested:
                idx = cb.findData(suggested[key])
                if idx >= 0:
                    cb.setCurrentIndex(idx)
        self.csv_val_btn.setEnabled(True)
        self.csv_commit_btn.setEnabled(False)

    def _current_mapping(self) -> dict[str, str]:
        return {k: str(cb.currentData()) for k, cb in self._mapping_combos.items() if cb.currentData()}

    def _validate_csv(self) -> None:
        user = self._get_current_user()
        if user is None or self._csv_preview is None:
            return
        try:
            self._staged_rows = self.cheque_service.stage_csv_rows(user, self._csv_preview, self._current_mapping())
        except (PermissionDeniedError, ChequeError) as exc:
            QMessageBox.warning(self, "Validation Error", str(exc))
            return
        self.staging_table.setRowCount(len(self._staged_rows))
        for i, sr in enumerate(self._staged_rows):
            cb = QTableWidgetItem()
            cb.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled)
            cb.setCheckState(Qt.CheckState.Unchecked)
            self.staging_table.setItem(i, 0, cb)
            self.staging_table.setItem(i, 1, QTableWidgetItem(str(sr.row_number)))
            self.staging_table.setItem(i, 2, QTableWidgetItem(sr.status.upper()))
            self.staging_table.setItem(i, 3, QTableWidgetItem(sr.cheque_number))
            self.staging_table.setItem(i, 4, QTableWidgetItem(sr.payee_name))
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
        batch = self.cheque_service.commit_csv_import(user, self._csv_preview, self._current_mapping(), self._staged_rows)
        QMessageBox.information(
            self,
            "Import Complete",
            f"Imported: {batch.accepted_rows}  |  Rejected/Excluded: {batch.rejected_rows}  |  Duplicates: {batch.duplicate_rows}",
        )
        self._staged_rows = []
        self.staging_table.setRowCount(0)
        self.csv_commit_btn.setEnabled(False)
        self.refresh_all()

    def _refresh_import_history(self, user: AuthenticatedUser) -> None:
        rows = self.cheque_service.list_import_history(user)
        self.imp_hist_table.setRowCount(len(rows))
        for i, b in enumerate(rows):
            self.imp_hist_table.setItem(i, 0, QTableWidgetItem(b.imported_at))
            self.imp_hist_table.setItem(i, 1, QTableWidgetItem(b.source_file_name))
            self.imp_hist_table.setItem(i, 2, QTableWidgetItem(str(b.total_rows)))
            self.imp_hist_table.setItem(i, 3, QTableWidgetItem(str(b.accepted_rows)))
            self.imp_hist_table.setItem(i, 4, QTableWidgetItem(str(b.duplicate_rows)))

    # ------------------------------------------------------------------
    # Tab 4: Print History (cheque jobs only)
    # ------------------------------------------------------------------
    def _build_history_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        self.hist_table = QTableWidget(0, 6)
        self.hist_table.setHorizontalHeaderLabels(["Submitted (UTC)", "Side", "Cheque ID", "Printer", "Mode", "Outcome"])
        self.hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.hist_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.hist_table, 1)
        return w

    def _refresh_print_history(self, user: AuthenticatedUser) -> None:
        rows = [
            j
            for j in self.print_service.list_print_history(user)
            if j.document_type in ("cheque_front", "cheque_back")
        ]
        self.hist_table.setRowCount(len(rows))
        for i, j in enumerate(rows):
            self.hist_table.setItem(i, 0, QTableWidgetItem(j.submitted_at))
            self.hist_table.setItem(i, 1, QTableWidgetItem(j.document_type))
            self.hist_table.setItem(i, 2, QTableWidgetItem(str(j.document_id)))
            self.hist_table.setItem(i, 3, QTableWidgetItem(j.printer_name or "-"))
            self.hist_table.setItem(i, 4, QTableWidgetItem(j.print_mode))
            self.hist_table.setItem(i, 5, QTableWidgetItem(j.outcome))
