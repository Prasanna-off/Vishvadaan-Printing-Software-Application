"""Phase 4 UI: Printer Profiles, Print Preview, Calibration Test, Calibration History & Print History."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter, QPixmap
from PySide6.QtPrintSupport import QPrintDialog, QPrinter
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSlider,
    QTableWidget,
    QTableWidgetItem,
    QTabWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import (
    PERM_CALIBRATION_APPROVE,
    PERM_PRINTERS_MANAGE,
    AuthenticatedUser,
    PermissionDeniedError,
)
from app.domain.templates import (
    CATEGORY_TO_TEMPLATE_TYPE,
    DOCUMENT_CATEGORIES,
    KNOWN_STATIONERY_DIMENSIONS_MM,
    STATIONERY_TYPES,
    TEMPLATE_TYPE_TO_CATEGORIES,
    PrintTemplateSpec,
    is_category_compatible_with_template,
)
from app.infrastructure.printing.physical_renderer import (
    A4AlignmentSpec,
    compute_a4_stationery_origin_mm,
    configure_printer_for_a4_landscape,
    configure_printer_for_stationery,
    get_available_windows_printers,
    render_calibration_pdf,
    render_calibration_sheet_to_painter,
    render_template_to_painter,
    render_template_to_pdf,
    test_printer_connection,
    validate_effective_printer_settings,
)
from app.ui.paper_positioning_canvas import (
    A4_LANDSCAPE_HEIGHT_MM,
    A4_LANDSCAPE_WIDTH_MM,
    A4PositioningView,
    get_stationery_dimensions_mm,
)
from app.services.calibration_service import CalibrationService
from app.services.print_service import PrintSafetyError, PrintService
from app.services.printer_profile_service import (
    PrinterProfile,
    PrinterProfileError,
    PrinterProfileService,
)
from app.services.template_service import TemplateService


class _PrinterProfileDialog(QDialog):
    """Create or edit a local printer profile (never hardcodes printer names)."""

    def __init__(
        self,
        *,
        profile: PrinterProfile | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setWindowTitle("Edit Printer Profile" if profile else "Add Printer Profile")
        self.setModal(True)
        self.setFixedWidth(480)

        layout = QVBoxLayout(self)
        form = QFormLayout()
        form.setSpacing(8)

        self.profile_name_input = QLineEdit(profile.profile_name if profile else "")
        self.profile_name_input.setPlaceholderText("e.g. Office Laser Printer")
        form.addRow("Profile Name *", self.profile_name_input)

        printer_row = QHBoxLayout()
        self.printer_combo = QComboBox()
        self.printer_combo.setEditable(True)
        refresh_btn = QPushButton("Refresh")
        refresh_btn.setProperty("class", "secondaryBtn")
        refresh_btn.clicked.connect(self._refresh_printers)
        printer_row.addWidget(self.printer_combo, 1)
        printer_row.addWidget(refresh_btn)
        form.addRow("Windows Printer *", printer_row)
        self._refresh_printers(profile.printer_name if profile else None)

        self.custom_size_check = QCheckBox("Driver supports custom paper sizes")
        self.custom_size_check.setChecked(profile.custom_paper_supported if profile else False)
        form.addRow("Custom Paper", self.custom_size_check)

        off_row = QHBoxLayout()
        self.gx_spin = QDoubleSpinBox()
        self.gx_spin.setRange(-50.0, 50.0)
        self.gx_spin.setSingleStep(0.25)
        self.gx_spin.setSuffix(" mm")
        self.gx_spin.setValue(profile.x_offset_mm if profile else 0.0)
        self.gy_spin = QDoubleSpinBox()
        self.gy_spin.setRange(-50.0, 50.0)
        self.gy_spin.setSingleStep(0.25)
        self.gy_spin.setSuffix(" mm")
        self.gy_spin.setValue(profile.y_offset_mm if profile else 0.0)
        off_row.addWidget(QLabel("X:"))
        off_row.addWidget(self.gx_spin)
        off_row.addWidget(QLabel("Y:"))
        off_row.addWidget(self.gy_spin)
        form.addRow("Global Offset", off_row)

        self.tray_input = QLineEdit(profile.paper_tray or "" if profile else "")
        self.tray_input.setPlaceholderText("e.g. Manual Feed Tray (optional)")
        form.addRow("Paper Tray / Feed", self.tray_input)

        self.duplex_combo = QComboBox()
        for code, lbl in (("none", "None / Manual Re-feed"), ("long_edge", "Long Edge"), ("short_edge", "Short Edge")):
            self.duplex_combo.addItem(lbl, code)
        if profile:
            idx = self.duplex_combo.findData(profile.duplex_preference)
            if idx >= 0:
                self.duplex_combo.setCurrentIndex(idx)
        form.addRow("Duplex Preference", self.duplex_combo)

        self.feed_notes_input = QTextEdit(profile.feed_notes or "" if profile else "")
        self.feed_notes_input.setFixedHeight(54)
        self.feed_notes_input.setPlaceholderText("Cheque/stationery feed edge & face-up/down notes")
        form.addRow("Feed Notes", self.feed_notes_input)

        layout.addLayout(form)

        btns = QHBoxLayout()
        btns.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setProperty("class", "secondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        save_btn = QPushButton("Save Profile")
        save_btn.setProperty("class", "primaryBtn")
        save_btn.clicked.connect(self.accept)
        btns.addWidget(cancel_btn)
        btns.addWidget(save_btn)
        layout.addLayout(btns)

    def _refresh_printers(self, selected: str | None = None) -> None:
        current = selected if selected is not None else self.printer_combo.currentText()
        self.printer_combo.clear()
        for name in get_available_windows_printers():
            self.printer_combo.addItem(name)
        if current:
            self.printer_combo.setCurrentText(current)


class PrintingPage(QWidget):
    """Unified Phase 4 hub: Printer Profiles, Print Preview, Calibration & History."""

    def __init__(
        self,
        *,
        template_service: TemplateService,
        profile_service: PrinterProfileService,
        calibration_service: CalibrationService,
        print_service: PrintService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        self.template_service = template_service
        self.profile_service = profile_service
        self.calibration_service = calibration_service
        self.print_service = print_service
        self._get_current_user = get_current_user

        self._profiles_cache: list[PrinterProfile] = []
        self._templates_cache: list[PrintTemplateSpec] = []
        self._syncing_preview_selectors = False

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_profiles_tab(), "Printer Profiles")
        self.tabs.addTab(self._build_preview_tab(), "Print Preview")
        self.tabs.addTab(self._build_calibration_tab(), "Calibration Test")
        self.tabs.addTab(self._build_calibration_history_tab(), "Calibration History")
        self.tabs.addTab(self._build_print_history_tab(), "Print History")
        self.tabs.addTab(self._build_positioning_tab(), "Paper Positioning")
        root.addWidget(self.tabs, 1)

    def refresh_all(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        self._reload_profiles(user)
        self._reload_templates(user)
        self._reload_calibration_history(user)
        self._reload_print_history(user)

    # ------------------------------------------------------------------
    # Tab 1: Printer Profiles
    # ------------------------------------------------------------------
    def _build_profiles_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        bar = QHBoxLayout()
        self.add_prof_btn = QPushButton("+ Add Profile")
        self.add_prof_btn.setProperty("class", "primaryBtn")
        self.add_prof_btn.clicked.connect(self._add_profile)
        self.edit_prof_btn = QPushButton("Edit")
        self.edit_prof_btn.setProperty("class", "secondaryBtn")
        self.edit_prof_btn.clicked.connect(self._edit_profile)
        self.default_prof_btn = QPushButton("Set Default")
        self.default_prof_btn.setProperty("class", "secondaryBtn")
        self.default_prof_btn.clicked.connect(self._set_default_profile)
        self.test_conn_btn = QPushButton("Test Connection")
        self.test_conn_btn.setProperty("class", "secondaryBtn")
        self.test_conn_btn.clicked.connect(self._test_connection)
        self.del_prof_btn = QPushButton("Delete")
        self.del_prof_btn.setProperty("class", "dangerBtn")
        self.del_prof_btn.clicked.connect(self._delete_profile)
        refresh_btn = QPushButton("Refresh Printers")
        refresh_btn.setProperty("class", "secondaryBtn")
        refresh_btn.clicked.connect(self.refresh_all)

        for b in (
            self.add_prof_btn,
            self.edit_prof_btn,
            self.default_prof_btn,
            self.test_conn_btn,
            self.del_prof_btn,
        ):
            bar.addWidget(b)
        bar.addStretch()
        bar.addWidget(refresh_btn)
        layout.addLayout(bar)

        self.profiles_empty_banner = QLabel("")
        self.profiles_empty_banner.setProperty("class", "infoBanner")
        self.profiles_empty_banner.setWordWrap(True)
        self.profiles_empty_banner.hide()
        layout.addWidget(self.profiles_empty_banner)

        self.profiles_table = QTableWidget(0, 6)
        self.profiles_table.setHorizontalHeaderLabels(
            ["Profile Name", "Windows Printer", "Global Offset (mm)", "Custom Paper", "Calibration", "Default"]
        )
        self.profiles_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.profiles_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.profiles_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.profiles_table.setAlternatingRowColors(True)
        self.profiles_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.profiles_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.profiles_table, 1)
        return w

    def _reload_profiles(self, user: AuthenticatedUser) -> None:
        can_manage = user.has_permission(PERM_PRINTERS_MANAGE)
        for b in (self.add_prof_btn, self.edit_prof_btn, self.default_prof_btn, self.del_prof_btn):
            b.setEnabled(can_manage)

        self._profiles_cache = self.profile_service.list_profiles(user)
        self.profiles_table.setRowCount(len(self._profiles_cache))
        self.preview_printer_combo.clear()
        self.cal_printer_combo.clear()
        self.pos_printer_combo.blockSignals(True)
        prev_pos_pid = self.pos_printer_combo.currentData()
        self.pos_printer_combo.clear()

        detected = get_available_windows_printers()
        if not self._profiles_cache:
            if detected:
                self.profiles_empty_banner.setText(
                    f"No printer profiles configured yet. Detected {len(detected)} Windows printer(s): "
                    f"{', '.join(detected[:5])}. Click '+ Add Profile' to configure your office printer."
                )
            else:
                self.profiles_empty_banner.setText(
                    "No printer profiles configured and no Windows printers were detected on this PC. "
                    "Install/connect your laser printer driver and click 'Refresh Printers'."
                )
            self.profiles_empty_banner.show()
            self.preview_printer_combo.addItem("(No printer profile configured)", None)
            self.cal_printer_combo.addItem("(No printer profile configured)", None)
            self.pos_printer_combo.addItem("(No printer profile configured)", None)
        else:
            self.profiles_empty_banner.hide()

        for idx, p in enumerate(self._profiles_cache):
            self.profiles_table.setItem(idx, 0, QTableWidgetItem(p.profile_name))
            self.profiles_table.setItem(idx, 1, QTableWidgetItem(p.printer_name))
            self.profiles_table.setItem(
                idx, 2, QTableWidgetItem(f"X {p.x_offset_mm:+.2f}, Y {p.y_offset_mm:+.2f}")
            )
            self.profiles_table.setItem(idx, 3, QTableWidgetItem("Yes" if p.custom_paper_supported else "Unconfirmed"))
            self.profiles_table.setItem(idx, 4, QTableWidgetItem(p.calibration_status.replace("_", " ").title()))
            self.profiles_table.setItem(idx, 5, QTableWidgetItem("DEFAULT" if p.is_default else ""))

            label = f"{p.profile_name} ({p.printer_name})"
            self.preview_printer_combo.addItem(label, p.id)
            self.cal_printer_combo.addItem(label, p.id)
            self.pos_printer_combo.addItem(label, p.id)

        if prev_pos_pid is not None:
            idx = self.pos_printer_combo.findData(prev_pos_pid)
            if idx >= 0:
                self.pos_printer_combo.setCurrentIndex(idx)
        self.pos_printer_combo.blockSignals(False)

        self._update_production_print_state()

    def _selected_profile(self) -> PrinterProfile | None:
        row = self.profiles_table.currentRow()
        if 0 <= row < len(self._profiles_cache):
            return self._profiles_cache[row]
        QMessageBox.information(self, "Select Profile", "Please select a printer profile first.")
        return None

    def _add_profile(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        dlg = _PrinterProfileDialog(parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.profile_service.create_profile(
                user,
                profile_name=dlg.profile_name_input.text(),
                printer_name=dlg.printer_combo.currentText(),
                x_offset_mm=dlg.gx_spin.value(),
                y_offset_mm=dlg.gy_spin.value(),
                custom_paper_supported=dlg.custom_size_check.isChecked(),
                paper_tray=dlg.tray_input.text(),
                duplex_preference=str(dlg.duplex_combo.currentData()),
                feed_notes=dlg.feed_notes_input.toPlainText(),
                set_default=len(self._profiles_cache) == 0,
            )
            self.refresh_all()
        except (PermissionDeniedError, PrinterProfileError) as exc:
            QMessageBox.warning(self, "Could Not Add Profile", str(exc))

    def _edit_profile(self) -> None:
        user = self._get_current_user()
        prof = self._selected_profile()
        if user is None or prof is None:
            return
        dlg = _PrinterProfileDialog(profile=prof, parent=self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return
        try:
            self.profile_service.update_profile(
                user,
                prof.id,
                profile_name=dlg.profile_name_input.text(),
                printer_name=dlg.printer_combo.currentText(),
                x_offset_mm=dlg.gx_spin.value(),
                y_offset_mm=dlg.gy_spin.value(),
                custom_paper_supported=dlg.custom_size_check.isChecked(),
                paper_tray=dlg.tray_input.text(),
                duplex_preference=str(dlg.duplex_combo.currentData()),
                feed_notes=dlg.feed_notes_input.toPlainText(),
            )
            self.refresh_all()
        except (PermissionDeniedError, PrinterProfileError) as exc:
            QMessageBox.warning(self, "Could Not Update Profile", str(exc))

    def _set_default_profile(self) -> None:
        user = self._get_current_user()
        prof = self._selected_profile()
        if user is None or prof is None:
            return
        self.profile_service.set_default_profile(user, prof.id)
        self.refresh_all()

    def _test_connection(self) -> None:
        prof = self._selected_profile()
        if prof is None:
            return
        ok, msg = test_printer_connection(prof.printer_name)
        if ok:
            QMessageBox.information(self, "Printer Found", msg)
        else:
            QMessageBox.warning(self, "Printer Unavailable", msg)

    def _delete_profile(self) -> None:
        user = self._get_current_user()
        prof = self._selected_profile()
        if user is None or prof is None:
            return
        try:
            self.profile_service.delete_profile(user, prof.id)
            self.refresh_all()
        except (PermissionDeniedError, PrinterProfileError) as exc:
            QMessageBox.warning(self, "Could Not Delete Profile", str(exc))

    # ------------------------------------------------------------------
    # Tab 2: Print Preview
    # ------------------------------------------------------------------
    def _build_preview_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        ctrl = QHBoxLayout()
        ctrl.addWidget(QLabel("Category:"))
        self.preview_category_combo = QComboBox()
        for code, lbl in DOCUMENT_CATEGORIES:
            self.preview_category_combo.addItem(lbl, code)
        self.preview_category_combo.currentIndexChanged.connect(self._on_preview_category_changed)
        ctrl.addWidget(self.preview_category_combo)

        ctrl.addWidget(QLabel("Template:"))
        self.preview_template_combo = QComboBox()
        self.preview_template_combo.currentIndexChanged.connect(self._on_preview_template_changed)
        ctrl.addWidget(self.preview_template_combo, 1)

        ctrl.addWidget(QLabel("Printer:"))
        self.preview_printer_combo = QComboBox()
        self.preview_printer_combo.currentIndexChanged.connect(self._render_preview)
        ctrl.addWidget(self.preview_printer_combo)

        self.preview_scan_check = QCheckBox("Show Reference Scan (Preview Only)")
        self.preview_scan_check.setChecked(True)
        self.preview_scan_check.toggled.connect(self._render_preview)
        ctrl.addWidget(self.preview_scan_check)
        layout.addLayout(ctrl)

        zoom_bar = QHBoxLayout()
        self._preview_zoom = 1.0
        self._preview_pixmap_raw: QPixmap | None = None
        for label, cb in (
            ("Fit Window", self._preview_fit_window),
            ("Fit Width", self._preview_fit_width),
            ("100%", lambda: self._set_preview_zoom(1.0)),
            ("−", lambda: self._set_preview_zoom(self._preview_zoom - 0.15)),
            ("+", lambda: self._set_preview_zoom(self._preview_zoom + 0.15)),
        ):
            b = QPushButton(label)
            b.setProperty("class", "secondaryBtn")
            b.clicked.connect(cb)
            zoom_bar.addWidget(b)
        self.preview_zoom_label = QLabel("100%")
        zoom_bar.addWidget(self.preview_zoom_label)
        zoom_bar.addStretch()
        layout.addLayout(zoom_bar)

        self.preview_scroll = QScrollArea()
        self.preview_scroll.setWidgetResizable(False)
        self.preview_image_label = QLabel("Select a template to preview physical layout.")
        self.preview_image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_scroll.setWidget(self.preview_image_label)
        layout.addWidget(self.preview_scroll, 1)

        btn_row = QHBoxLayout()
        self.preview_info = QLabel("")
        self.preview_info.setProperty("class", "muted")
        btn_row.addWidget(self.preview_info, 1)

        pdf_btn = QPushButton("Export Test PDF")
        pdf_btn.setProperty("class", "secondaryBtn")
        pdf_btn.clicked.connect(self._export_preview_pdf)

        test_btn = QPushButton("Test Print (Plain Paper)")
        test_btn.setProperty("class", "secondaryBtn")
        test_btn.clicked.connect(lambda: self._execute_print(mode="test"))

        self.prod_print_btn = QPushButton("Production Print")
        self.prod_print_btn.setProperty("class", "primaryBtn")
        self.prod_print_btn.clicked.connect(lambda: self._execute_print(mode="production"))

        btn_row.addWidget(pdf_btn)
        btn_row.addWidget(test_btn)
        btn_row.addWidget(self.prod_print_btn)
        layout.addLayout(btn_row)
        return w

    def _reload_templates(self, user: AuthenticatedUser) -> None:
        self._templates_cache = self.template_service.list_templates(user, include_archived=False)
        self._sync_preview_templates_for_category()
        self._reload_positioning_canvas()

    def _on_preview_category_changed(self) -> None:
        if self._syncing_preview_selectors:
            return
        self._sync_preview_templates_for_category()
        self._render_preview()

    def _sync_preview_templates_for_category(self) -> None:
        cat = str(self.preview_category_combo.currentData() or "")
        expected_type = CATEGORY_TO_TEMPLATE_TYPE.get(cat)
        self._syncing_preview_selectors = True
        try:
            self.preview_template_combo.clear()
            matching = [
                t
                for t in self._templates_cache
                if expected_type is None or t.template_type == expected_type
            ]
            if not matching:
                self.preview_template_combo.addItem(
                    f"(No template available for {cat})", None
                )
            for t in matching:
                tag = " [ACTIVE]" if t.is_active else ""
                self.preview_template_combo.addItem(
                    f"{t.template_name} — {t.type_display} v{t.version_number} ({t.status}){tag}",
                    t.id,
                )
        finally:
            self._syncing_preview_selectors = False
        self._update_production_print_state()

    def _on_preview_template_changed(self) -> None:
        if self._syncing_preview_selectors:
            return
        tid = self.preview_template_combo.currentData()
        if tid is not None:
            match = next((t for t in self._templates_cache if t.id == int(tid)), None)
            if match is not None:
                cur_cat = str(self.preview_category_combo.currentData() or "")
                if not is_category_compatible_with_template(cur_cat, match.template_type):
                    allowed = TEMPLATE_TYPE_TO_CATEGORIES.get(match.template_type, ())
                    if allowed:
                        self._syncing_preview_selectors = True
                        try:
                            idx = self.preview_category_combo.findData(allowed[0])
                            if idx >= 0:
                                self.preview_category_combo.setCurrentIndex(idx)
                        finally:
                            self._syncing_preview_selectors = False
        self._update_production_print_state()
        self._render_preview()

    def _update_production_print_state(self) -> None:
        if not hasattr(self, "prod_print_btn"):
            return
        has_printer = self.preview_printer_combo.currentData() is not None
        has_template = self.preview_template_combo.currentData() is not None
        self.prod_print_btn.setEnabled(has_printer and has_template)

    def _selected_preview_template(self) -> PrintTemplateSpec | None:
        user = self._get_current_user()
        tid = self.preview_template_combo.currentData()
        if user is None or tid is None:
            return None
        return self.template_service.get_template(user, int(tid))

    def _current_offsets(self, template_type: str, printer_combo: QComboBox) -> tuple[float, float, PrinterProfile | None]:
        user = self._get_current_user()
        pid = printer_combo.currentData()
        if user is None or pid is None:
            return 0.0, 0.0, None
        prof = self.profile_service.get_profile(user, int(pid))
        ox, oy = self.profile_service.compute_total_offset(prof.id, template_type)
        return ox, oy, prof

    def _set_preview_zoom(self, zoom: float) -> None:
        self._preview_zoom = max(0.25, min(3.0, float(zoom)))
        self.preview_zoom_label.setText(f"{int(round(self._preview_zoom * 100))}%")
        if self._preview_pixmap_raw is not None and not self._preview_pixmap_raw.isNull():
            scaled = self._preview_pixmap_raw.scaled(
                int(self._preview_pixmap_raw.width() * self._preview_zoom),
                int(self._preview_pixmap_raw.height() * self._preview_zoom),
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self.preview_image_label.setPixmap(scaled)
            self.preview_image_label.resize(scaled.size())

    def _preview_fit_window(self) -> None:
        if self._preview_pixmap_raw is None or self._preview_pixmap_raw.isNull():
            return
        vp = self.preview_scroll.viewport().size()
        zx = (vp.width() - 16) / max(1, self._preview_pixmap_raw.width())
        zy = (vp.height() - 16) / max(1, self._preview_pixmap_raw.height())
        self._set_preview_zoom(min(zx, zy))

    def _preview_fit_width(self) -> None:
        if self._preview_pixmap_raw is None or self._preview_pixmap_raw.isNull():
            return
        vp = self.preview_scroll.viewport().size()
        zx = (vp.width() - 24) / max(1, self._preview_pixmap_raw.width())
        self._set_preview_zoom(zx)

    def _render_preview(self) -> None:
        t = self._selected_preview_template()
        if t is None:
            self.preview_image_label.setText("No templates available yet. Create one in Print Designer.")
            self.preview_info.setText("")
            return
        ox, oy, prof = self._current_offsets(t.template_type, self.preview_printer_combo)
        a4_align = self.profile_service.get_a4_alignment(prof.id, t.template_type) if prof is not None else None
        dpi = 120.0
        if a4_align is not None and a4_align.paper_mode == "a4":
            is_land = a4_align.orientation.lower() == "landscape"
            canvas_w_mm = 297.0 if is_land else 210.0
            canvas_h_mm = 210.0 if is_land else 297.0
        else:
            canvas_w_mm = t.width_mm
            canvas_h_mm = t.height_mm
        img_w = max(200, int(canvas_w_mm * dpi / 25.4))
        img_h = max(120, int(canvas_h_mm * dpi / 25.4))
        image = QImage(img_w, img_h, QImage.Format.Format_ARGB32)
        image.fill(Qt.GlobalColor.white)

        painter = QPainter(image)
        cat = str(self.preview_category_combo.currentData() or "")
        render_template_to_painter(
            painter,
            t,
            {},
            offset_x_mm=ox,
            offset_y_mm=oy,
            dpi_x=dpi,
            dpi_y=dpi,
            context={"document_category": cat, "crossing_enabled": True, "is_institution": True},
            include_scan=self.preview_scan_check.isChecked(),
            is_test_print=True,
            a4_alignment=a4_align,
        )
        painter.end()

        self._preview_pixmap_raw = QPixmap.fromImage(image)
        self._set_preview_zoom(self._preview_zoom)
        p_label = prof.profile_name if prof else "No printer profile"
        mode_lbl = f"A4 ({a4_align.h_align}/{a4_align.v_align})" if (a4_align and a4_align.paper_mode == "a4") else "Stationery"
        self.preview_info.setText(
            f"{t.width_mm:.1f} × {t.height_mm:.1f} mm  |  Mode: {mode_lbl}  |  Printer: {p_label}  |  Total Offset: X {ox:+.2f} mm, Y {oy:+.2f} mm"
        )

    def _export_preview_pdf(self) -> None:
        t = self._selected_preview_template()
        if t is None:
            return
        ox, oy, _prof = self._current_offsets(t.template_type, self.preview_printer_combo)
        dest, _ = QFileDialog.getSaveFileName(
            self, "Export Physical-Size Test PDF", f"{t.template_name}_test.pdf", "PDF Files (*.pdf)"
        )
        if not dest:
            return
        cat = str(self.preview_category_combo.currentData() or "")
        a4_align = self.profile_service.get_a4_alignment(prof.id, t.template_type) if prof is not None else None
        warnings = render_template_to_pdf(
            Path(dest),
            t,
            {},
            offset_x_mm=ox,
            offset_y_mm=oy,
            context={"document_category": cat, "crossing_enabled": True, "is_institution": True},
            include_scan=False,
            is_test_print=True,
            a4_alignment=a4_align,
        )
        msg = f"Test PDF exported at physical size ({t.width_mm:.1f} × {t.height_mm:.1f} mm):\n{dest}"
        if warnings:
            msg += "\n\nWarnings:\n- " + "\n- ".join(warnings)
        QMessageBox.information(self, "Test PDF Saved", msg)

    def _execute_print(self, *, mode: str) -> None:
        user = self._get_current_user()
        t = self._selected_preview_template()
        if user is None or t is None:
            return
        ox, oy, prof = self._current_offsets(t.template_type, self.preview_printer_combo)
        cat = str(self.preview_category_combo.currentData() or "")

        if mode == "production":
            if prof is None:
                QMessageBox.warning(
                    self,
                    "Printer Profile Required",
                    "Configure and select a valid printer profile before production printing.",
                )
                return
            try:
                self.print_service.validate_production_print(user, t, document_category=cat)
            except (PermissionDeniedError, PrintSafetyError) as exc:
                QMessageBox.warning(self, "Production Print Blocked", str(exc))
                return
            reply = QMessageBox.warning(
                self,
                "Confirm Production Print",
                f"Document: {cat}\nTemplate: {t.template_name} (v{t.version_number})\n"
                f"Size: {t.width_mm:.1f} × {t.height_mm:.1f} mm\n"
                f"Printer: {prof.printer_name if prof else '(choose in dialog)'}\n"
                "Reference scan will NOT be printed.\n\nProceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            if reply != QMessageBox.StandardButton.Yes:
                return

        a4_align = self.profile_service.get_a4_alignment(prof.id, t.template_type) if prof is not None else None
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
                user,
                document_type=t.template_type,
                document_id=0,
                document_category=cat,
                template=t,
                printer_profile_id=prof.id if prof else None,
                printer_name=printer.printerName(),
                print_mode=mode,
                outcome="failed",
                status_note="Could not start printer painter",
            )
            QMessageBox.critical(self, "Print Failed", "Could not start the printer job.")
            return

        try:
            render_template_to_painter(
                painter,
                t,
                {},
                offset_x_mm=ox,
                offset_y_mm=oy,
                dpi_x=effective.dpi_x,
                dpi_y=effective.dpi_y,
                context={"document_category": cat, "crossing_enabled": True, "is_institution": True},
                include_scan=False,
                is_test_print=(mode == "test"),
                a4_alignment=a4_align,
            )
        finally:
            painter.end()

        self.print_service.record_print_job(
            user,
            document_type=t.template_type,
            document_id=0,
            document_category=cat,
            template=t,
            printer_profile_id=prof.id if prof else None,
            printer_name=printer.printerName(),
            print_mode=mode,
            outcome="submitted",
            status_note="Submitted to OS print spooler — verify physical output on paper.",
        )
        QMessageBox.information(
            self,
            "Job Submitted",
            "Print job submitted to the Windows spooler.\n"
            "Verify physical alignment on paper — submission does not guarantee physical success.",
        )
        self._reload_print_history(user)

    # ------------------------------------------------------------------
    # Tab 3: Guided Calibration Test
    # ------------------------------------------------------------------
    def _build_calibration_tab(self) -> QWidget:
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        guide = QLabel(
            "Guided Calibration: (1) Select printer profile & stationery layout → "
            "(2) Print calibration sheet on plain paper at 100% actual size (disable fit-to-page) → "
            "(3) Hold over blank stationery against light → (4) Enter measured X/Y corrections (mm) → "
            "(5) Repeat at least 3 times → (6) Administrator explicitly approves calibration."
        )
        guide.setProperty("class", "infoBanner")
        guide.setWordWrap(True)
        layout.addWidget(guide)

        card = QFrame()
        card.setProperty("class", "card")
        form = QFormLayout(card)
        form.setContentsMargins(16, 14, 16, 14)
        form.setSpacing(8)

        self.cal_printer_combo = QComboBox()
        form.addRow("1. Printer Profile", self.cal_printer_combo)

        self.cal_type_combo = QComboBox()
        for code, lbl in STATIONERY_TYPES:
            self.cal_type_combo.addItem(lbl, code)
        self.cal_type_combo.currentIndexChanged.connect(self._sync_calibration_dimensions)
        form.addRow("2. Stationery Layout", self.cal_type_combo)

        dim_row = QHBoxLayout()
        self.cal_w_spin = QDoubleSpinBox()
        self.cal_w_spin.setRange(20.0, 500.0)
        self.cal_w_spin.setDecimals(1)
        self.cal_w_spin.setSuffix(" mm")
        self.cal_h_spin = QDoubleSpinBox()
        self.cal_h_spin.setRange(20.0, 500.0)
        self.cal_h_spin.setDecimals(1)
        self.cal_h_spin.setSuffix(" mm")
        self.cal_unlock_dims_check = QCheckBox("Override size")
        self.cal_unlock_dims_check.setToolTip("Allow administrator to enter a custom measured stationery size")
        self.cal_unlock_dims_check.toggled.connect(self._toggle_cal_dims_editable)
        dim_row.addWidget(self.cal_w_spin)
        dim_row.addWidget(QLabel("×"))
        dim_row.addWidget(self.cal_h_spin)
        dim_row.addWidget(self.cal_unlock_dims_check)
        form.addRow("Paper Size", dim_row)
        self._sync_calibration_dimensions()
        self._toggle_cal_dims_editable(False)

        corr_row = QHBoxLayout()
        self.cal_mx_spin = QDoubleSpinBox()
        self.cal_mx_spin.setRange(-30.0, 30.0)
        self.cal_mx_spin.setSingleStep(0.25)
        self.cal_mx_spin.setSuffix(" mm")
        self.cal_my_spin = QDoubleSpinBox()
        self.cal_my_spin.setRange(-30.0, 30.0)
        self.cal_my_spin.setSingleStep(0.25)
        self.cal_my_spin.setSuffix(" mm")
        self.cal_scope_combo = QComboBox()
        self.cal_scope_combo.addItem("Template-specific offset (this layout only)", "template")
        self.cal_scope_combo.addItem("Global printer offset (all templates)", "global")
        corr_row.addWidget(QLabel("ΔX:"))
        corr_row.addWidget(self.cal_mx_spin)
        corr_row.addWidget(QLabel("ΔY:"))
        corr_row.addWidget(self.cal_my_spin)
        corr_row.addWidget(self.cal_scope_combo, 1)
        form.addRow("Measured Correction", corr_row)
        layout.addWidget(card)

        btns = QHBoxLayout()
        cal_pdf_btn = QPushButton("Export Calibration PDF")
        cal_pdf_btn.setProperty("class", "secondaryBtn")
        cal_pdf_btn.clicked.connect(self._export_calibration_pdf)
        cal_apply_btn = QPushButton("Apply Offset Correction")
        cal_apply_btn.setProperty("class", "secondaryBtn")
        cal_apply_btn.clicked.connect(self._apply_calibration_correction)
        cal_approve_btn = QPushButton("Approve Calibration")
        cal_approve_btn.setProperty("class", "primaryBtn")
        cal_approve_btn.clicked.connect(self._approve_calibration)
        btns.addWidget(cal_pdf_btn)
        btns.addWidget(cal_apply_btn)
        btns.addStretch()
        btns.addWidget(cal_approve_btn)
        layout.addLayout(btns)

        refeed = QFrame()
        refeed.setProperty("class", "card")
        rl = QVBoxLayout(refeed)
        rl.setContentsMargins(16, 12, 16, 12)
        rt = QLabel("CHEQUE FRONT & REVERSE MANUAL RE-FEED GUIDE")
        rt.setProperty("class", "cardTitle")
        rb = QLabel(
            "1. Cheque Front and Cheque Reverse are separate layouts with independent offsets.\n"
            "2. Print the Cheque Front test sheet on plain paper cut to 213.5 × 94 mm.\n"
            "3. Mark which edge entered the printer first and which side faced up.\n"
            "4. Flip/rotate the sacrificial sheet according to your printer's feed path, confirm orientation, and test Cheque Reverse.\n"
            "5. Never print on live cheque leaves until 3 repeated plain-paper checks align cleanly."
        )
        rb.setProperty("class", "cardBody")
        rb.setWordWrap(True)
        rl.addWidget(rt)
        rl.addWidget(rb)
        layout.addWidget(refeed)
        layout.addStretch()

        scroll.setWidget(w)
        return scroll

    def _sync_calibration_dimensions(self) -> None:
        code = str(self.cal_type_combo.currentData())
        dims = KNOWN_STATIONERY_DIMENSIONS_MM.get(code)
        if dims is not None:
            self.cal_w_spin.setValue(dims[0])
            self.cal_h_spin.setValue(dims[1])
        if hasattr(self, "cal_unlock_dims_check"):
            self.cal_unlock_dims_check.setChecked(False)

    def _toggle_cal_dims_editable(self, checked: bool) -> None:
        user = self._get_current_user()
        allowed = checked and (user is None or user.has_permission(PERM_PRINTERS_MANAGE))
        self.cal_w_spin.setEnabled(allowed)
        self.cal_h_spin.setEnabled(allowed)

    def open_template_for_test_print(self, template: PrintTemplateSpec) -> None:
        """Jump straight to Print Preview with compatible category & ``template`` selected."""
        self.refresh_all()
        self.tabs.setCurrentIndex(1)
        allowed = TEMPLATE_TYPE_TO_CATEGORIES.get(template.template_type, ())
        if allowed:
            self._syncing_preview_selectors = True
            try:
                cidx = self.preview_category_combo.findData(allowed[0])
                if cidx >= 0:
                    self.preview_category_combo.setCurrentIndex(cidx)
            finally:
                self._syncing_preview_selectors = False
            self._sync_preview_templates_for_category()
        if template.id is not None:
            idx = self.preview_template_combo.findData(template.id)
            if idx >= 0:
                self.preview_template_combo.setCurrentIndex(idx)
        self._render_preview()

    def _export_calibration_pdf(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        t_type = str(self.cal_type_combo.currentData())
        ox, oy, prof = self._current_offsets(t_type, self.cal_printer_combo)
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save Calibration Test Sheet PDF", f"calibration_{t_type}.pdf", "PDF Files (*.pdf)"
        )
        if not dest:
            return
        setup = render_calibration_pdf(
            Path(dest),
            width_mm=self.cal_w_spin.value(),
            height_mm=self.cal_h_spin.value(),
            orientation="landscape",
            offset_x_mm=ox,
            offset_y_mm=oy,
            printer_label=prof.profile_name if prof else "",
            template_label=t_type,
        )
        if prof is not None:
            self.calibration_service.record_test_print(
                user, printer_profile_id=prof.id, template_type=t_type
            )
            self._reload_calibration_history(user)
        msg = f"Calibration sheet saved:\n{dest}\nPrint at 100% actual size (disable fit-to-page)."
        if setup.warnings:
            msg += "\n\nWarnings:\n- " + "\n- ".join(setup.warnings)
        QMessageBox.information(self, "Calibration PDF Saved", msg)

    def _apply_calibration_correction(self) -> None:
        user = self._get_current_user()
        pid = self.cal_printer_combo.currentData()
        if user is None or pid is None:
            return
        t_type = str(self.cal_type_combo.currentData())
        scope = str(self.cal_scope_combo.currentData())
        try:
            self.calibration_service.apply_correction(
                user,
                printer_profile_id=int(pid),
                template_type=t_type,
                measured_x_mm=self.cal_mx_spin.value(),
                measured_y_mm=self.cal_my_spin.value(),
                scope=scope,
            )
            self.cal_mx_spin.setValue(0.0)
            self.cal_my_spin.setValue(0.0)
            self.refresh_all()
            QMessageBox.information(self, "Offset Applied", f"Updated {scope} offset correction.")
        except (PermissionDeniedError, PrinterProfileError) as exc:
            QMessageBox.warning(self, "Error", str(exc))

    def _approve_calibration(self) -> None:
        user = self._get_current_user()
        pid = self.cal_printer_combo.currentData()
        if user is None or pid is None:
            return
        if not user.has_permission(PERM_CALIBRATION_APPROVE):
            QMessageBox.warning(self, "Permission Denied", "Approving calibration requires administrator permission.")
            return
        t_type = str(self.cal_type_combo.currentData())
        self.calibration_service.approve_calibration(
            user, printer_profile_id=int(pid), template_type=t_type
        )
        self.refresh_all()
        QMessageBox.information(self, "Calibration Approved", "Calibration approval recorded in history and audit log.")

    # ------------------------------------------------------------------
    # Tab 4: Calibration History
    # ------------------------------------------------------------------
    def _build_calibration_history_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        self.cal_hist_table = QTableWidget(0, 7)
        self.cal_hist_table.setHorizontalHeaderLabels(
            ["Timestamp (UTC)", "Printer", "Layout", "Global Offset", "Template Offset", "Status", "User"]
        )
        self.cal_hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.cal_hist_table.setAlternatingRowColors(True)
        self.cal_hist_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.cal_hist_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.cal_hist_table, 1)
        return w

    def _reload_calibration_history(self, user: AuthenticatedUser) -> None:
        rows = self.calibration_service.list_history(user)
        self.cal_hist_table.setRowCount(len(rows))
        for idx, r in enumerate(rows):
            self.cal_hist_table.setItem(idx, 0, QTableWidgetItem(r.created_at))
            self.cal_hist_table.setItem(idx, 1, QTableWidgetItem(r.printer_name))
            self.cal_hist_table.setItem(idx, 2, QTableWidgetItem(r.template_type))
            self.cal_hist_table.setItem(
                idx, 3, QTableWidgetItem(f"{r.global_x_offset_mm:+.2f}, {r.global_y_offset_mm:+.2f}")
            )
            self.cal_hist_table.setItem(
                idx, 4, QTableWidgetItem(f"{r.template_x_offset_mm:+.2f}, {r.template_y_offset_mm:+.2f}")
            )
            self.cal_hist_table.setItem(idx, 5, QTableWidgetItem(r.status))
            self.cal_hist_table.setItem(idx, 6, QTableWidgetItem(r.performed_by_name or "-"))

    # ------------------------------------------------------------------
    # Tab 5: Print History
    # ------------------------------------------------------------------
    def _build_print_history_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        self.print_hist_table = QTableWidget(0, 7)
        self.print_hist_table.setHorizontalHeaderLabels(
            ["Submitted (UTC)", "Mode", "Category", "Template", "Printer", "Outcome", "Operator"]
        )
        self.print_hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.print_hist_table.setAlternatingRowColors(True)
        self.print_hist_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.print_hist_table.horizontalHeader().setStretchLastSection(True)
        layout.addWidget(self.print_hist_table, 1)
        return w

    def _reload_print_history(self, user: AuthenticatedUser) -> None:
        rows = self.print_service.list_print_history(user)
        self.print_hist_table.setRowCount(len(rows))
        for idx, r in enumerate(rows):
            self.print_hist_table.setItem(idx, 0, QTableWidgetItem(r.submitted_at))
            self.print_hist_table.setItem(idx, 1, QTableWidgetItem(r.print_mode.upper()))
            self.print_hist_table.setItem(idx, 2, QTableWidgetItem(r.document_category or r.document_type))
            tpl_lbl = f"#{r.template_id} v{r.template_version}" if r.template_id else "-"
            self.print_hist_table.setItem(idx, 3, QTableWidgetItem(tpl_lbl))
            self.print_hist_table.setItem(idx, 4, QTableWidgetItem(r.printer_name or "-"))
            self.print_hist_table.setItem(idx, 5, QTableWidgetItem(r.outcome))
            self.print_hist_table.setItem(idx, 6, QTableWidgetItem(r.operator_name or "-"))

    # ------------------------------------------------------------------
    # Tab 6: Paper Positioning
    # ------------------------------------------------------------------
    def _build_positioning_tab(self) -> QWidget:
        w = QWidget()
        layout = QVBoxLayout(w)
        layout.setContentsMargins(14, 14, 14, 14)
        layout.setSpacing(10)

        self._pos_updating = False

        # Top selector row: Printer Profile + Template/Side + Reference Scan toggle
        top_row = QHBoxLayout()
        top_row.addWidget(QLabel("Printer Profile:"))
        self.pos_printer_combo = QComboBox()
        self.pos_printer_combo.currentIndexChanged.connect(self._reload_positioning_canvas)
        top_row.addWidget(self.pos_printer_combo, 1)

        top_row.addWidget(QLabel("Template / Side:"))
        self.pos_template_combo = QComboBox()
        for ttype, label in (
            ("donation_receipt", "Donation Receipt"),
            ("payment_voucher", "Payment Voucher"),
            ("cheque_front", "Cheque Front"),
            ("cheque_reverse", "Cheque Reverse"),
        ):
            self.pos_template_combo.addItem(label, ttype)
        self.pos_template_combo.currentIndexChanged.connect(self._reload_positioning_canvas)
        top_row.addWidget(self.pos_template_combo, 1)

        self.pos_scan_check = QCheckBox("Show Reference Scan")
        self.pos_scan_check.setChecked(True)
        self.pos_scan_check.toggled.connect(self._on_pos_scan_toggled)
        top_row.addWidget(self.pos_scan_check)
        layout.addLayout(top_row)

        # Interactive A4 Landscape Canvas (297 x 210 mm)
        self.pos_canvas = A4PositioningView(self)
        self.pos_canvas.setMinimumHeight(440)
        self.pos_canvas.positionChanged.connect(self._on_pos_canvas_moved)
        self.pos_canvas.zoomChanged.connect(self._on_pos_canvas_zoom_changed)
        layout.addWidget(self.pos_canvas, 1)

        # X / Y Sliders + Numeric Inputs (0.1 mm precision)
        xy_row = QHBoxLayout()
        xy_row.setSpacing(10)

        xy_row.addWidget(QLabel("X (mm):"))
        self.pos_x_slider = QSlider(Qt.Orientation.Horizontal)
        self.pos_x_slider.setRange(0, 1260)
        self.pos_x_slider.valueChanged.connect(self._on_pos_x_slider_changed)
        xy_row.addWidget(self.pos_x_slider, 1)

        self.pos_x_input = QDoubleSpinBox()
        self.pos_x_input.setDecimals(1)
        self.pos_x_input.setSingleStep(0.1)
        self.pos_x_input.setSuffix(" mm")
        self.pos_x_input.setRange(0.0, 126.0)
        self.pos_x_input.valueChanged.connect(self._on_pos_x_input_changed)
        xy_row.addWidget(self.pos_x_input)

        xy_row.addSpacing(12)
        xy_row.addWidget(QLabel("Y (mm):"))
        self.pos_y_slider = QSlider(Qt.Orientation.Horizontal)
        self.pos_y_slider.setRange(0, 800)
        self.pos_y_slider.valueChanged.connect(self._on_pos_y_slider_changed)
        xy_row.addWidget(self.pos_y_slider, 1)

        self.pos_y_input = QDoubleSpinBox()
        self.pos_y_input.setDecimals(1)
        self.pos_y_input.setSingleStep(0.1)
        self.pos_y_input.setSuffix(" mm")
        self.pos_y_input.setRange(0.0, 80.0)
        self.pos_y_input.valueChanged.connect(self._on_pos_y_input_changed)
        xy_row.addWidget(self.pos_y_input)
        layout.addLayout(xy_row)

        # Alignment buttons, Arrow fine adjustment, Zoom, and Action buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)

        self.pos_left_btn = QPushButton("Left")
        self.pos_left_btn.setProperty("class", "secondaryBtn")
        self.pos_left_btn.clicked.connect(lambda: self._set_positioning_xy(x=0.0))
        self.pos_center_btn = QPushButton("Centre")
        self.pos_center_btn.setProperty("class", "secondaryBtn")
        self.pos_center_btn.clicked.connect(lambda: self._set_positioning_xy(x="center"))
        self.pos_right_btn = QPushButton("Right")
        self.pos_right_btn.setProperty("class", "secondaryBtn")
        self.pos_right_btn.clicked.connect(lambda: self._set_positioning_xy(x="max"))

        self.pos_top_btn = QPushButton("Top")
        self.pos_top_btn.setProperty("class", "secondaryBtn")
        self.pos_top_btn.clicked.connect(lambda: self._set_positioning_xy(y=0.0))
        self.pos_middle_btn = QPushButton("Middle")
        self.pos_middle_btn.setProperty("class", "secondaryBtn")
        self.pos_middle_btn.clicked.connect(lambda: self._set_positioning_xy(y="center"))
        self.pos_bottom_btn = QPushButton("Bottom")
        self.pos_bottom_btn.setProperty("class", "secondaryBtn")
        self.pos_bottom_btn.clicked.connect(lambda: self._set_positioning_xy(y="max"))

        for b in (
            self.pos_left_btn,
            self.pos_center_btn,
            self.pos_right_btn,
            self.pos_top_btn,
            self.pos_middle_btn,
            self.pos_bottom_btn,
        ):
            btn_row.addWidget(b)

        btn_row.addSpacing(8)
        self.pos_nudge_left_btn = QPushButton("◀")
        self.pos_nudge_left_btn.setFixedWidth(32)
        self.pos_nudge_left_btn.setToolTip("Nudge Left 0.1 mm (or use Arrow keys)")
        self.pos_nudge_left_btn.clicked.connect(lambda: self.pos_canvas.nudge(-0.1, 0.0))
        self.pos_nudge_up_btn = QPushButton("▲")
        self.pos_nudge_up_btn.setFixedWidth(32)
        self.pos_nudge_up_btn.setToolTip("Nudge Up 0.1 mm (or use Arrow keys)")
        self.pos_nudge_up_btn.clicked.connect(lambda: self.pos_canvas.nudge(0.0, -0.1))
        self.pos_nudge_down_btn = QPushButton("▼")
        self.pos_nudge_down_btn.setFixedWidth(32)
        self.pos_nudge_down_btn.setToolTip("Nudge Down 0.1 mm (or use Arrow keys)")
        self.pos_nudge_down_btn.clicked.connect(lambda: self.pos_canvas.nudge(0.0, 0.1))
        self.pos_nudge_right_btn = QPushButton("▶")
        self.pos_nudge_right_btn.setFixedWidth(32)
        self.pos_nudge_right_btn.setToolTip("Nudge Right 0.1 mm (or use Arrow keys)")
        self.pos_nudge_right_btn.clicked.connect(lambda: self.pos_canvas.nudge(0.1, 0.0))
        for b in (
            self.pos_nudge_left_btn,
            self.pos_nudge_up_btn,
            self.pos_nudge_down_btn,
            self.pos_nudge_right_btn,
        ):
            b.setProperty("class", "secondaryBtn")
            btn_row.addWidget(b)

        btn_row.addStretch()

        self.pos_zoom_out_btn = QPushButton("-")
        self.pos_zoom_out_btn.setFixedWidth(30)
        self.pos_zoom_out_btn.setProperty("class", "secondaryBtn")
        self.pos_zoom_out_btn.clicked.connect(lambda: self.pos_canvas.set_zoom_percent(self.pos_zoom_slider.value() - 15))
        self.pos_zoom_slider = QSlider(Qt.Orientation.Horizontal)
        self.pos_zoom_slider.setRange(25, 400)
        self.pos_zoom_slider.setValue(100)
        self.pos_zoom_slider.setFixedWidth(100)
        self.pos_zoom_slider.valueChanged.connect(self.pos_canvas.set_zoom_percent)
        self.pos_zoom_in_btn = QPushButton("+")
        self.pos_zoom_in_btn.setFixedWidth(30)
        self.pos_zoom_in_btn.setProperty("class", "secondaryBtn")
        self.pos_zoom_in_btn.clicked.connect(lambda: self.pos_canvas.set_zoom_percent(self.pos_zoom_slider.value() + 15))
        self.pos_zoom_100_btn = QPushButton("100%")
        self.pos_zoom_100_btn.setProperty("class", "secondaryBtn")
        self.pos_zoom_100_btn.clicked.connect(lambda: self.pos_canvas.set_zoom_percent(100))
        self.pos_fit_btn = QPushButton("Fit Window")
        self.pos_fit_btn.setProperty("class", "secondaryBtn")
        self.pos_fit_btn.clicked.connect(self.pos_canvas.fit_window)
        self.pos_zoom_label = QLabel("100%")

        for widget in (
            self.pos_zoom_out_btn,
            self.pos_zoom_slider,
            self.pos_zoom_in_btn,
            self.pos_zoom_label,
            self.pos_zoom_100_btn,
            self.pos_fit_btn,
        ):
            btn_row.addWidget(widget)

        layout.addLayout(btn_row)

        # Action row: Status + Reset / Save / Test Print
        action_row = QHBoxLayout()
        self.pos_status = QLabel("Select a printer profile and template/side to position on A4 Landscape (297 × 210 mm).")
        self.pos_status.setProperty("class", "muted")
        action_row.addWidget(self.pos_status, 1)

        self.pos_reset_btn = QPushButton("Reset Position")
        self.pos_reset_btn.setProperty("class", "secondaryBtn")
        self.pos_reset_btn.clicked.connect(self._on_pos_reset)
        action_row.addWidget(self.pos_reset_btn)

        self.pos_save_btn = QPushButton("Save Position")
        self.pos_save_btn.setProperty("class", "primaryBtn")
        self.pos_save_btn.clicked.connect(self._on_pos_save)
        action_row.addWidget(self.pos_save_btn)

        self.pos_test_print_btn = QPushButton("Test Print")
        self.pos_test_print_btn.setProperty("class", "secondaryBtn")
        self.pos_test_print_btn.clicked.connect(self._on_pos_test_print)
        action_row.addWidget(self.pos_test_print_btn)
        layout.addLayout(action_row)

        return w

    def _selected_positioning_template(self) -> tuple[str, PrintTemplateSpec | None]:
        ttype = str(self.pos_template_combo.currentData() or "donation_receipt")
        matching = [t for t in self._templates_cache if t.template_type == ttype]
        active = next((t for t in matching if t.is_active), None)
        return ttype, (active or (matching[0] if matching else None))

    def _positioning_bounds_mm(self) -> tuple[float, float, float, float]:
        ttype, tpl = self._selected_positioning_template()
        w_mm, h_mm = get_stationery_dimensions_mm(ttype, tpl)
        max_x = max(0.0, round(A4_LANDSCAPE_WIDTH_MM - w_mm, 1))
        max_y = max(0.0, round(A4_LANDSCAPE_HEIGHT_MM - h_mm, 1))
        return w_mm, h_mm, max_x, max_y

    def _reload_positioning_canvas(self) -> None:
        ttype, tpl = self._selected_positioning_template()
        w_mm, h_mm, max_x, max_y = self._positioning_bounds_mm()

        pid = self.pos_printer_combo.currentData()
        x_mm, y_mm = 0.0, 0.0
        if pid is not None:
            align = self.profile_service.get_a4_alignment(int(pid), ttype)
            if align.paper_mode.lower() == "a4":
                ox, oy, _, _ = compute_a4_stationery_origin_mm(
                    stationery_width_mm=w_mm,
                    stationery_height_mm=h_mm,
                    alignment=align,
                )
                x_mm = round(max(0.0, min(max_x, ox)), 1)
                y_mm = round(max(0.0, min(max_y, oy)), 1)

        cats = TEMPLATE_TYPE_TO_CATEGORIES.get(ttype, ("DR",))
        ctx = {"document_category": cats[0] if cats else "DR", "crossing_enabled": True, "is_institution": True}

        self._pos_updating = True
        try:
            self.pos_x_slider.setRange(0, int(round(max_x * 10)))
            self.pos_y_slider.setRange(0, int(round(max_y * 10)))
            self.pos_x_input.setRange(0.0, max_x)
            self.pos_y_input.setRange(0.0, max_y)

            cx, cy = self.pos_canvas.set_stationery(
                width_mm=w_mm,
                height_mm=h_mm,
                template=tpl,
                sample_data={},
                context=ctx,
                show_scan=self.pos_scan_check.isChecked(),
                x_mm=x_mm,
                y_mm=y_mm,
            )
            self._sync_pos_controls(cx, cy)
            self._update_pos_status(cx, cy, w_mm, h_mm, max_x, max_y)
        finally:
            self._pos_updating = False

    def _sync_pos_controls(self, x_mm: float, y_mm: float) -> None:
        self.pos_x_slider.setValue(int(round(x_mm * 10)))
        self.pos_y_slider.setValue(int(round(y_mm * 10)))
        self.pos_x_input.setValue(round(x_mm, 1))
        self.pos_y_input.setValue(round(y_mm, 1))

    def _update_pos_status(
        self,
        x_mm: float,
        y_mm: float,
        w_mm: float,
        h_mm: float,
        max_x: float,
        max_y: float,
    ) -> None:
        self.pos_status.setText(
            f"Stationery: {w_mm:.1f} × {h_mm:.1f} mm  |  "
            f"Position: X = {x_mm:.1f} mm (0–{max_x:.1f}), Y = {y_mm:.1f} mm (0–{max_y:.1f})  |  "
            "Tip: Drag stationery or use Arrow keys (Shift+Arrow = 1 mm)"
        )

    def _apply_pos_xy(self, x_mm: float, y_mm: float, *, update_canvas: bool = True) -> None:
        if self._pos_updating:
            return
        w_mm, h_mm, max_x, max_y = self._positioning_bounds_mm()
        self._pos_updating = True
        try:
            cx = round(max(0.0, min(max_x, float(x_mm))), 1)
            cy = round(max(0.0, min(max_y, float(y_mm))), 1)
            if update_canvas:
                cx, cy = self.pos_canvas.set_stationery_position(cx, cy)
            self._sync_pos_controls(cx, cy)
            self._update_pos_status(cx, cy, w_mm, h_mm, max_x, max_y)
        finally:
            self._pos_updating = False

    def _on_pos_canvas_moved(self, x_mm: float, y_mm: float) -> None:
        self._apply_pos_xy(x_mm, y_mm, update_canvas=False)

    def _on_pos_x_slider_changed(self, val: int) -> None:
        self._apply_pos_xy(val / 10.0, self.pos_y_input.value())

    def _on_pos_y_slider_changed(self, val: int) -> None:
        self._apply_pos_xy(self.pos_x_input.value(), val / 10.0)

    def _on_pos_x_input_changed(self, val: float) -> None:
        self._apply_pos_xy(val, self.pos_y_input.value())

    def _on_pos_y_input_changed(self, val: float) -> None:
        self._apply_pos_xy(self.pos_x_input.value(), val)

    def _set_positioning_xy(self, *, x=None, y=None) -> None:
        _w, _h, max_x, max_y = self._positioning_bounds_mm()
        target_x = self.pos_x_input.value()
        target_y = self.pos_y_input.value()
        if x == "center":
            target_x = round(max_x / 2.0, 1)
        elif x == "max":
            target_x = max_x
        elif x is not None:
            target_x = float(x)

        if y == "center":
            target_y = round(max_y / 2.0, 1)
        elif y == "max":
            target_y = max_y
        elif y is not None:
            target_y = float(y)

        self._apply_pos_xy(target_x, target_y)

    def _on_pos_scan_toggled(self, checked: bool) -> None:
        self.pos_canvas.set_show_scan(checked)

    def _on_pos_canvas_zoom_changed(self, pct: int) -> None:
        self.pos_zoom_slider.blockSignals(True)
        self.pos_zoom_slider.setValue(pct)
        self.pos_zoom_slider.blockSignals(False)
        self.pos_zoom_label.setText(f"{pct}%")

    def _on_pos_reset(self) -> None:
        self._apply_pos_xy(0.0, 0.0)

    def _on_pos_save(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        pid = self.pos_printer_combo.currentData()
        if pid is None:
            QMessageBox.warning(self, "No Printer Profile", "Create and select a printer profile first.")
            return
        ttype, _tpl = self._selected_positioning_template()
        x_mm = round(self.pos_x_input.value(), 1)
        y_mm = round(self.pos_y_input.value(), 1)
        try:
            self.profile_service.save_a4_alignment(
                user,
                printer_profile_id=int(pid),
                template_type=ttype,
                alignment=A4AlignmentSpec(
                    paper_mode="a4",
                    h_align="left",
                    v_align="top",
                    margin_left_mm=x_mm,
                    margin_top_mm=y_mm,
                    orientation="landscape",
                    rotation_deg=0,
                ),
            )
            QMessageBox.information(
                self,
                "Position Saved",
                f"Saved A4 Landscape position for {self.pos_template_combo.currentText()}:\n"
                f"X = {x_mm:.1f} mm, Y = {y_mm:.1f} mm",
            )
        except PermissionDeniedError as exc:
            QMessageBox.warning(self, "Permission Denied", str(exc))

    def _on_pos_test_print(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        ttype, tpl = self._selected_positioning_template()
        if tpl is None:
            QMessageBox.warning(self, "No Template", "No template found for the selected layout.")
            return
        pid = self.pos_printer_combo.currentData()
        prof = next((p for p in self._profiles_cache if p.id == pid), None)
        x_mm = round(self.pos_x_input.value(), 1)
        y_mm = round(self.pos_y_input.value(), 1)
        w_mm, h_mm, _mx, _my = self._positioning_bounds_mm()
        a4_align = A4AlignmentSpec(
            paper_mode="a4",
            h_align="left",
            v_align="top",
            margin_left_mm=x_mm,
            margin_top_mm=y_mm,
            orientation="landscape",
            rotation_deg=0,
        )

        printer = QPrinter(QPrinter.PrinterMode.HighResolution)
        configure_printer_for_a4_landscape(
            printer,
            printer_name=prof.printer_name if prof else None,
            stationery_x_mm=x_mm,
            stationery_y_mm=y_mm,
            stationery_w_mm=w_mm,
            stationery_h_mm=h_mm,
        )
        dlg = QPrintDialog(printer, self)
        if dlg.exec() != QDialog.DialogCode.Accepted:
            return

        effective = validate_effective_printer_settings(
            printer,
            stationery_x_mm=x_mm,
            stationery_y_mm=y_mm,
            stationery_w_mm=w_mm,
            stationery_h_mm=h_mm,
        )
        if effective.warnings:
            QMessageBox.warning(self, "Printer Settings / Margin Warning", "\n".join(effective.warnings))

        painter = QPainter()
        if not painter.begin(printer):
            QMessageBox.critical(self, "Print Failed", "Could not start the printer job.")
            return

        cats = TEMPLATE_TYPE_TO_CATEGORIES.get(ttype, ("DR",))
        try:
            render_template_to_painter(
                painter,
                tpl,
                {},
                offset_x_mm=0.0,
                offset_y_mm=0.0,
                dpi_x=effective.dpi_x,
                dpi_y=effective.dpi_y,
                context={"document_category": cats[0] if cats else "DR", "crossing_enabled": True, "is_institution": True},
                include_scan=False,
                is_test_print=True,
                use_sample_fallback=True,
                a4_alignment=a4_align,
            )
        finally:
            painter.end()

        self.print_service.record_print_job(
            user,
            document_type=ttype,
            document_id=0,
            document_category=cats[0] if cats else None,
            template=tpl,
            printer_profile_id=prof.id if prof else None,
            printer_name=printer.printerName(),
            print_mode="test",
            outcome="submitted",
            status_note=f"A4 Positioning test print at X={x_mm:.1f} mm, Y={y_mm:.1f} mm",
        )
        self._reload_print_history(user)

