"""Three-panel scan-based stationery Template Designer page (Phase 3).

Left panel: available reusable fields, layers list, add text, duplicate, delete, copy/paste.
Centre panel: millimetre rulers, zoomable/pannable canvas, scan background, grid, warnings bar.
Right panel: numeric mm coordinates, font/bold/italic, alignment, wrap, max lines, spacing, visibility.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDoubleSpinBox,
    QFileDialog,
    QFormLayout,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import (
    PERM_TEMPLATES_MANAGE,
    PERM_TEMPLATES_VIEW,
    AuthenticatedUser,
    PermissionDeniedError,
)
from app.domain.templates import (
    REUSABLE_FIELDS,
    VALID_H_ALIGNMENTS,
    VALID_ROTATIONS,
    VALID_V_ALIGNMENTS,
    VALID_WRAP_MODES,
    VISIBILITY_CONDITIONS,
    PrintTemplateSpec,
    TemplateFieldSpec,
    detect_boundary_warnings,
    detect_overlapping_fields,
)
from app.services.template_service import TemplateError, TemplateService
from app.ui.print_designer.canvas import RulerWidget, StationeryCanvas
from app.ui.print_designer.template_dialogs import (
    NewTemplateDialog,
    TemplateLibraryDialog,
)


class PrintDesignerPage(QWidget):
    """Professional three-panel visual template designer."""

    def __init__(
        self,
        *,
        template_service: TemplateService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        on_test_print_requested: Callable[[PrintTemplateSpec], None] | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        self.template_service = template_service
        self._get_current_user = get_current_user
        self._on_test_print_requested = on_test_print_requested
        self._current_template: PrintTemplateSpec | None = None
        self._clipboard_field: TemplateFieldSpec | None = None
        self._updating_inspector = False
        self._syncing_layers = False

        root = QVBoxLayout(self)
        root.setContentsMargins(12, 10, 12, 10)
        root.setSpacing(8)

        root.addWidget(self._build_top_toolbar())
        root.addWidget(self._build_canvas_toolbar())

        self.info_banner = QLabel(
            "Open an existing template from Library or click '+ New Template' to begin. "
            "Exact paper dimensions in mm must be entered from physical blank stationery."
        )
        self.info_banner.setProperty("class", "infoBanner")
        self.info_banner.setWordWrap(True)
        root.addWidget(self.info_banner)

        # Three-panel splitter
        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(self._build_left_panel())
        splitter.addWidget(self._build_centre_panel())
        splitter.addWidget(self._build_right_panel())
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setStretchFactor(2, 0)
        splitter.setSizes([235, 680, 275])
        root.addWidget(splitter, 1)

        # Live warning bar
        self.warning_label = QLabel("")
        self.warning_label.setProperty("class", "errorBanner")
        self.warning_label.setWordWrap(True)
        self.warning_label.hide()
        root.addWidget(self.warning_label)

        self._setup_shortcuts()
        self._set_editor_enabled(False)

    # ------------------------------------------------------------------
    # Toolbars
    # ------------------------------------------------------------------
    def _build_top_toolbar(self) -> QFrame:
        bar = QFrame()
        bar.setProperty("class", "card")
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(10, 6, 10, 6)
        layout.setSpacing(6)

        self.library_btn = QPushButton("Template Library")
        self.library_btn.setProperty("class", "secondaryBtn")
        self.library_btn.clicked.connect(self._open_library)

        self.new_btn = QPushButton("+ New Template")
        self.new_btn.setProperty("class", "primaryBtn")
        self.new_btn.clicked.connect(self._new_template)

        self.upload_scan_btn = QPushButton("Upload Scan")
        self.upload_scan_btn.setProperty("class", "secondaryBtn")
        self.upload_scan_btn.clicked.connect(self._upload_scan)

        self.dup_ver_btn = QPushButton("Duplicate Version")
        self.dup_ver_btn.setProperty("class", "secondaryBtn")
        self.dup_ver_btn.clicked.connect(self._duplicate_template)

        self.save_btn = QPushButton("Save Draft")
        self.save_btn.setProperty("class", "primaryBtn")
        self.save_btn.clicked.connect(self._save_draft)

        self.approve_btn = QPushButton("Approve")
        self.approve_btn.setProperty("class", "secondaryBtn")
        self.approve_btn.clicked.connect(self._approve_template)

        self.activate_btn = QPushButton("Activate")
        self.activate_btn.setProperty("class", "secondaryBtn")
        self.activate_btn.clicked.connect(self._activate_template)

        self.archive_btn = QPushButton("Archive")
        self.archive_btn.setProperty("class", "dangerBtn")
        self.archive_btn.clicked.connect(self._archive_template)

        self.test_print_btn = QPushButton("Test Print")
        self.test_print_btn.setProperty("class", "secondaryBtn")
        self.test_print_btn.setToolTip("Open Calibration / Test Print for this template")
        self.test_print_btn.clicked.connect(self._request_test_print)

        layout.addWidget(self.library_btn)
        layout.addWidget(self.new_btn)
        layout.addWidget(self.upload_scan_btn)
        layout.addWidget(self.dup_ver_btn)
        layout.addStretch()
        self.template_status_label = QLabel("No template open")
        self.template_status_label.setProperty("class", "pill")
        layout.addWidget(self.template_status_label)
        layout.addWidget(self.save_btn)
        layout.addWidget(self.approve_btn)
        layout.addWidget(self.activate_btn)
        layout.addWidget(self.test_print_btn)
        layout.addWidget(self.archive_btn)
        return bar

    def _build_canvas_toolbar(self) -> QFrame:
        bar = QFrame()
        layout = QHBoxLayout(bar)
        layout.setContentsMargins(2, 0, 2, 0)
        layout.setSpacing(6)

        self.undo_btn = QPushButton("Undo")
        self.undo_btn.setProperty("class", "secondaryBtn")
        self.undo_btn.clicked.connect(lambda: self.canvas.undo_stack.undo())
        self.redo_btn = QPushButton("Redo")
        self.redo_btn.setProperty("class", "secondaryBtn")
        self.redo_btn.clicked.connect(lambda: self.canvas.undo_stack.redo())

        self.zoom_out_btn = QPushButton("−")
        self.zoom_out_btn.setProperty("class", "secondaryBtn")
        self.zoom_out_btn.setFixedWidth(34)
        self.zoom_out_btn.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom / 1.15))

        self.zoom_label = QLabel("100%")
        self.zoom_label.setFixedWidth(48)
        self.zoom_label.setAlignment(Qt.AlignmentFlag.AlignCenter)

        self.zoom_in_btn = QPushButton("+")
        self.zoom_in_btn.setProperty("class", "secondaryBtn")
        self.zoom_in_btn.setFixedWidth(34)
        self.zoom_in_btn.clicked.connect(lambda: self.canvas.set_zoom(self.canvas.zoom * 1.15))

        self.zoom_fit_btn = QPushButton("Fit")
        self.zoom_fit_btn.setProperty("class", "secondaryBtn")
        self.zoom_fit_btn.clicked.connect(lambda: self.canvas.zoom_to_fit())

        self.pan_check = QCheckBox("Pan")
        self.pan_check.toggled.connect(lambda checked: self.canvas.set_pan_mode(checked))

        self.show_scan_check = QCheckBox("Show Scan")
        self.show_scan_check.setChecked(True)
        self.show_scan_check.toggled.connect(self._toggle_scan)

        self.scan_rot_ccw_btn = QPushButton("↺ 90°")
        self.scan_rot_ccw_btn.setProperty("class", "secondaryBtn")
        self.scan_rot_ccw_btn.setToolTip("Rotate reference scan 90° anticlockwise")
        self.scan_rot_ccw_btn.clicked.connect(lambda: self._rotate_scan(-90))

        self.scan_rot_cw_btn = QPushButton("↻ 90°")
        self.scan_rot_cw_btn.setProperty("class", "secondaryBtn")
        self.scan_rot_cw_btn.setToolTip("Rotate reference scan 90° clockwise")
        self.scan_rot_cw_btn.clicked.connect(lambda: self._rotate_scan(90))

        self.scan_rot_180_btn = QPushButton("180°")
        self.scan_rot_180_btn.setProperty("class", "secondaryBtn")
        self.scan_rot_180_btn.setToolTip("Rotate reference scan 180°")
        self.scan_rot_180_btn.clicked.connect(lambda: self._rotate_scan(180))

        self.scan_rot_reset_btn = QPushButton("Reset 0°")
        self.scan_rot_reset_btn.setProperty("class", "secondaryBtn")
        self.scan_rot_reset_btn.setToolTip("Reset reference scan rotation to 0°")
        self.scan_rot_reset_btn.clicked.connect(lambda: self._set_scan_rotation(0))

        self.scan_rot_label = QLabel("Scan: 0°")
        self.scan_rot_label.setProperty("class", "pill")

        self.show_grid_check = QCheckBox("Grid")
        self.show_grid_check.setChecked(True)
        self.show_grid_check.toggled.connect(self._toggle_grid)

        self.snap_check = QCheckBox("Snap")
        self.snap_check.setChecked(True)
        self.snap_check.toggled.connect(self._toggle_snap)

        self.grid_spacing_spin = QDoubleSpinBox()
        self.grid_spacing_spin.setRange(0.5, 25.0)
        self.grid_spacing_spin.setSingleStep(0.5)
        self.grid_spacing_spin.setValue(5.0)
        self.grid_spacing_spin.setSuffix(" mm")
        self.grid_spacing_spin.valueChanged.connect(self._update_grid_spacing)

        layout.addWidget(self.undo_btn)
        layout.addWidget(self.redo_btn)
        layout.addSpacing(8)
        layout.addWidget(self.zoom_out_btn)
        layout.addWidget(self.zoom_label)
        layout.addWidget(self.zoom_in_btn)
        layout.addWidget(self.zoom_fit_btn)
        layout.addSpacing(8)
        layout.addWidget(self.pan_check)
        layout.addWidget(self.show_scan_check)
        layout.addWidget(self.scan_rot_ccw_btn)
        layout.addWidget(self.scan_rot_cw_btn)
        layout.addWidget(self.scan_rot_180_btn)
        layout.addWidget(self.scan_rot_reset_btn)
        layout.addWidget(self.scan_rot_label)
        layout.addSpacing(8)
        layout.addWidget(self.show_grid_check)
        layout.addWidget(self.snap_check)
        layout.addWidget(QLabel("Step:"))
        layout.addWidget(self.grid_spacing_spin)
        layout.addStretch()
        return bar

    # ------------------------------------------------------------------
    # Left Panel: Available Fields + Layers
    # ------------------------------------------------------------------
    def _build_left_panel(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("class", "card")
        panel.setMinimumWidth(210)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(10, 10, 10, 10)
        layout.setSpacing(6)

        lbl_fields = QLabel("AVAILABLE FIELDS")
        lbl_fields.setProperty("class", "cardTitle")
        layout.addWidget(lbl_fields)

        self.palette_list = QListWidget()
        for defn in REUSABLE_FIELDS:
            item = QListWidgetItem(defn.display_label)
            item.setData(Qt.ItemDataRole.UserRole, defn.field_key)
            self.palette_list.addItem(item)
        self.palette_list.itemDoubleClicked.connect(lambda _item: self._add_selected_palette_field())
        layout.addWidget(self.palette_list, 1)

        add_row = QHBoxLayout()
        self.add_field_btn = QPushButton("Add Field")
        self.add_field_btn.setProperty("class", "secondaryBtn")
        self.add_field_btn.clicked.connect(self._add_selected_palette_field)
        self.add_text_btn = QPushButton("+ Text")
        self.add_text_btn.setProperty("class", "secondaryBtn")
        self.add_text_btn.clicked.connect(self._add_static_text_field)
        add_row.addWidget(self.add_field_btn)
        add_row.addWidget(self.add_text_btn)
        layout.addLayout(add_row)

        layout.addSpacing(6)
        lbl_layers = QLabel("LAYERS")
        lbl_layers.setProperty("class", "cardTitle")
        layout.addWidget(lbl_layers)

        self.layers_list = QListWidget()
        self.layers_list.currentRowChanged.connect(self._on_layer_row_changed)
        layout.addWidget(self.layers_list, 1)

        layer_btns = QGridLayout()
        layer_btns.setSpacing(4)
        self.copy_btn = QPushButton("Copy")
        self.copy_btn.setProperty("class", "secondaryBtn")
        self.copy_btn.clicked.connect(self.copy_selected_field)
        self.paste_btn = QPushButton("Paste")
        self.paste_btn.setProperty("class", "secondaryBtn")
        self.paste_btn.clicked.connect(self.paste_field)
        self.dup_field_btn = QPushButton("Duplicate")
        self.dup_field_btn.setProperty("class", "secondaryBtn")
        self.dup_field_btn.clicked.connect(self.duplicate_selected_field)
        self.del_field_btn = QPushButton("Delete")
        self.del_field_btn.setProperty("class", "dangerBtn")
        self.del_field_btn.clicked.connect(self.delete_selected_field)
        layer_btns.addWidget(self.copy_btn, 0, 0)
        layer_btns.addWidget(self.paste_btn, 0, 1)
        layer_btns.addWidget(self.dup_field_btn, 1, 0)
        layer_btns.addWidget(self.del_field_btn, 1, 1)
        layout.addLayout(layer_btns)
        return panel

    # ------------------------------------------------------------------
    # Centre Panel: Rulers + Canvas
    # ------------------------------------------------------------------
    def _build_centre_panel(self) -> QWidget:
        container = QWidget()
        grid = QGridLayout(container)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(0)

        corner = QLabel("mm")
        corner.setAlignment(Qt.AlignmentFlag.AlignCenter)
        corner.setFixedSize(RulerWidget.RULER_THICKNESS, RulerWidget.RULER_THICKNESS)
        corner.setStyleSheet("background-color: #0f172a; color: #c9a24b; font-size: 7.5pt; font-weight: 700;")

        self.h_ruler = RulerWidget(Qt.Orientation.Horizontal)
        self.v_ruler = RulerWidget(Qt.Orientation.Vertical)
        self.canvas = StationeryCanvas()

        self.canvas.selection_changed.connect(self._on_canvas_selection_changed)
        self.canvas.fields_changed.connect(self._on_canvas_fields_changed)
        self.canvas.zoom_changed.connect(lambda z: self.zoom_label.setText(f"{int(round(z * 100))}%"))
        self.canvas.viewport_updated.connect(self._sync_rulers)

        grid.addWidget(corner, 0, 0)
        grid.addWidget(self.h_ruler, 0, 1)
        grid.addWidget(self.v_ruler, 1, 0)
        grid.addWidget(self.canvas, 1, 1)
        return container

    # ------------------------------------------------------------------
    # Right Panel: Properties Inspector
    # ------------------------------------------------------------------
    def _build_right_panel(self) -> QFrame:
        panel = QFrame()
        panel.setProperty("class", "card")
        panel.setMinimumWidth(250)
        outer = QVBoxLayout(panel)
        outer.setContentsMargins(10, 10, 10, 10)
        outer.setSpacing(6)

        title = QLabel("FIELD PROPERTIES (mm)")
        title.setProperty("class", "cardTitle")
        outer.addWidget(title)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)

        body = QWidget()
        form = QFormLayout(body)
        form.setContentsMargins(2, 4, 6, 4)
        form.setSpacing(7)

        self.prop_label = QLineEdit()
        self.prop_label.editingFinished.connect(self._apply_inspector_changes)
        form.addRow("Label", self.prop_label)

        self.prop_x = self._make_mm_spin(-100.0, 1000.0)
        self.prop_y = self._make_mm_spin(-100.0, 1000.0)
        self.prop_w = self._make_mm_spin(1.0, 1000.0)
        self.prop_h = self._make_mm_spin(1.0, 1000.0)
        form.addRow("X (mm)", self.prop_x)
        form.addRow("Y (mm)", self.prop_y)
        form.addRow("Width (mm)", self.prop_w)
        form.addRow("Height (mm)", self.prop_h)

        self.prop_font = QComboBox()
        self.prop_font.setEditable(True)
        common_fonts = ["Segoe UI", "Arial", "Calibri", "Times New Roman", "Courier New", "Nirmala UI"]
        system_fonts = QFontDatabase.families()
        ordered_fonts = common_fonts + [f for f in system_fonts if f not in common_fonts]
        self.prop_font.addItems(ordered_fonts[:80])
        self.prop_font.currentTextChanged.connect(lambda _t: self._apply_inspector_changes())
        form.addRow("Font", self.prop_font)

        self.prop_font_size = QDoubleSpinBox()
        self.prop_font_size.setRange(4.0, 72.0)
        self.prop_font_size.setSingleStep(0.5)
        self.prop_font_size.setSuffix(" pt")
        self.prop_font_size.valueChanged.connect(lambda _v: self._apply_inspector_changes())
        form.addRow("Size", self.prop_font_size)

        style_row = QHBoxLayout()
        self.prop_bold = QCheckBox("Bold")
        self.prop_italic = QCheckBox("Italic")
        self.prop_bold.toggled.connect(lambda _c: self._apply_inspector_changes())
        self.prop_italic.toggled.connect(lambda _c: self._apply_inspector_changes())
        style_row.addWidget(self.prop_bold)
        style_row.addWidget(self.prop_italic)
        form.addRow("Style", style_row)

        self.prop_rotation = QComboBox()
        for angle in VALID_ROTATIONS:
            self.prop_rotation.addItem(f"{angle}°", angle)
        self.prop_rotation.currentIndexChanged.connect(lambda _i: self._apply_inspector_changes())
        form.addRow("Rotation", self.prop_rotation)

        self.prop_h_align = QComboBox()
        for a in VALID_H_ALIGNMENTS:
            self.prop_h_align.addItem(a.title(), a)
        self.prop_h_align.currentIndexChanged.connect(lambda _i: self._apply_inspector_changes())
        form.addRow("H Align", self.prop_h_align)

        self.prop_v_align = QComboBox()
        for a in VALID_V_ALIGNMENTS:
            self.prop_v_align.addItem(a.title(), a)
        self.prop_v_align.currentIndexChanged.connect(lambda _i: self._apply_inspector_changes())
        form.addRow("V Align", self.prop_v_align)

        self.prop_wrap = QComboBox()
        for w in VALID_WRAP_MODES:
            self.prop_wrap.addItem("Word Wrap" if w == "word" else "No Wrap", w)
        self.prop_wrap.currentIndexChanged.connect(lambda _i: self._apply_inspector_changes())
        form.addRow("Wrap", self.prop_wrap)

        self.prop_max_lines = QSpinBox()
        self.prop_max_lines.setRange(0, 20)
        self.prop_max_lines.setSpecialValueText("Auto")
        self.prop_max_lines.valueChanged.connect(lambda _v: self._apply_inspector_changes())
        form.addRow("Max Lines", self.prop_max_lines)

        self.prop_line_spacing = QDoubleSpinBox()
        self.prop_line_spacing.setRange(0.5, 4.0)
        self.prop_line_spacing.setSingleStep(0.1)
        self.prop_line_spacing.setValue(1.0)
        self.prop_line_spacing.valueChanged.connect(lambda _v: self._apply_inspector_changes())
        form.addRow("Line Space", self.prop_line_spacing)

        self.prop_visible = QCheckBox("Visible")
        self.prop_visible.setChecked(True)
        self.prop_visible.toggled.connect(lambda _c: self._apply_inspector_changes())
        form.addRow("Display", self.prop_visible)

        self.prop_condition = QComboBox()
        for code, label in VISIBILITY_CONDITIONS:
            self.prop_condition.addItem(label, code)
        self.prop_condition.currentIndexChanged.connect(lambda _i: self._apply_inspector_changes())
        form.addRow("Condition", self.prop_condition)

        self.prop_format = QLineEdit()
        self.prop_format.setPlaceholderText("e.g. dd-MM-yyyy or #.00")
        self.prop_format.editingFinished.connect(self._apply_inspector_changes)
        form.addRow("Format", self.prop_format)

        self.prop_sample = QLineEdit()
        self.prop_sample.setPlaceholderText("Preview sample text")
        self.prop_sample.editingFinished.connect(self._apply_inspector_changes)
        form.addRow("Sample", self.prop_sample)

        scroll.setWidget(body)
        outer.addWidget(scroll, 1)
        return panel

    def _make_mm_spin(self, min_val: float, max_val: float) -> QDoubleSpinBox:
        spin = QDoubleSpinBox()
        spin.setRange(min_val, max_val)
        spin.setDecimals(2)
        spin.setSingleStep(0.5)
        spin.setSuffix(" mm")
        spin.valueChanged.connect(lambda _v: self._apply_inspector_changes())
        return spin

    def _setup_shortcuts(self) -> None:
        QShortcut(QKeySequence.StandardKey.Undo, self, activated=lambda: self.canvas.undo_stack.undo())
        QShortcut(QKeySequence.StandardKey.Redo, self, activated=lambda: self.canvas.undo_stack.redo())
        QShortcut(QKeySequence.StandardKey.Copy, self, activated=self.copy_selected_field)
        QShortcut(QKeySequence.StandardKey.Paste, self, activated=self.paste_field)
        QShortcut(QKeySequence.StandardKey.Delete, self, activated=self.delete_selected_field)

    # ------------------------------------------------------------------
    # Lifecycle & permissions
    # ------------------------------------------------------------------
    def refresh_permissions(self) -> None:
        user = self._get_current_user()
        can_view = user is not None and user.has_permission(PERM_TEMPLATES_VIEW)
        can_manage = user is not None and user.has_permission(PERM_TEMPLATES_MANAGE)
        self.library_btn.setEnabled(can_view)
        self.new_btn.setEnabled(can_manage)
        self._update_action_buttons(can_manage)

    def _update_action_buttons(self, can_manage: bool) -> None:
        t = self._current_template
        is_draft = t is not None and t.status == "draft"
        is_approved = t is not None and t.status == "approved"
        is_archived = t is not None and t.status == "archived"

        editable = can_manage and is_draft
        self.upload_scan_btn.setEnabled(editable)
        self.save_btn.setEnabled(editable)
        self.dup_ver_btn.setEnabled(can_manage and t is not None)
        self.approve_btn.setEnabled(can_manage and is_draft)
        self.activate_btn.setEnabled(can_manage and is_approved and not (t.is_active if t else False))
        self.test_print_btn.setEnabled(t is not None and self._on_test_print_requested is not None)
        self.archive_btn.setEnabled(can_manage and t is not None and not is_archived)

        for w in (
            self.add_field_btn,
            self.add_text_btn,
            self.copy_btn,
            self.paste_btn,
            self.dup_field_btn,
            self.del_field_btn,
            self.undo_btn,
            self.redo_btn,
            self.scan_rot_ccw_btn,
            self.scan_rot_cw_btn,
            self.scan_rot_180_btn,
            self.scan_rot_reset_btn,
        ):
            w.setEnabled(editable)

    def load_template(self, template: PrintTemplateSpec) -> None:
        user = self._get_current_user()
        can_manage = user is not None and user.has_permission(PERM_TEMPLATES_MANAGE)
        self._current_template = template
        read_only = not (can_manage and template.status == "draft")

        self.canvas.load_document(
            width_mm=template.width_mm,
            height_mm=template.height_mm,
            fields=template.fields,
            scan_path=template.reference_image_path,
            scan_rotation_deg=template.scan_rotation_deg,
            read_only=read_only,
        )
        self.scan_rot_label.setText(f"Scan: {template.scan_rotation_deg % 360}°")
        self.canvas.zoom_to_fit()

        active_tag = " • ACTIVE" if template.is_active else ""
        self.template_status_label.setText(
            f"{template.type_display} • v{template.version_number} • {template.status.upper()}{active_tag}"
        )
        self.info_banner.setText(
            f"{template.template_name} — {template.width_mm:.1f} × {template.height_mm:.1f} mm "
            f"({template.orientation}) | "
            + ("Draft (editable)" if not read_only else "Read-only — duplicate to edit a new draft version")
        )
        self._set_editor_enabled(True)
        self._update_action_buttons(can_manage)
        self._refresh_layers_and_warnings()
        self._sync_rulers()

    def _set_editor_enabled(self, enabled: bool) -> None:
        self.palette_list.setEnabled(enabled)
        self.layers_list.setEnabled(enabled)
        if not enabled:
            self._set_inspector_enabled(False)

    def _set_inspector_enabled(self, enabled: bool) -> None:
        user = self._get_current_user()
        can_edit = (
            enabled
            and user is not None
            and user.has_permission(PERM_TEMPLATES_MANAGE)
            and self._current_template is not None
            and self._current_template.status == "draft"
        )
        for w in (
            self.prop_label,
            self.prop_x,
            self.prop_y,
            self.prop_w,
            self.prop_h,
            self.prop_font,
            self.prop_font_size,
            self.prop_bold,
            self.prop_italic,
            self.prop_rotation,
            self.prop_h_align,
            self.prop_v_align,
            self.prop_wrap,
            self.prop_max_lines,
            self.prop_line_spacing,
            self.prop_visible,
            self.prop_condition,
            self.prop_format,
            self.prop_sample,
        ):
            w.setEnabled(can_edit)

    # ------------------------------------------------------------------
    # Template actions
    # ------------------------------------------------------------------
    def _new_template(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        dlg = NewTemplateDialog(self.template_service, user, parent=self)
        if dlg.exec() == NewTemplateDialog.DialogCode.Accepted and dlg.created_template:
            self.load_template(dlg.created_template)

    def _open_library(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        dlg = TemplateLibraryDialog(
            self.template_service,
            user,
            can_manage=user.has_permission(PERM_TEMPLATES_MANAGE),
            parent=self,
        )
        if dlg.exec() == TemplateLibraryDialog.DialogCode.Accepted and dlg.selected_template_id:
            try:
                loaded = self.template_service.get_template(user, dlg.selected_template_id)
                self.load_template(loaded)
            except (PermissionDeniedError, TemplateError) as exc:
                QMessageBox.warning(self, "Could Not Open Template", str(exc))

    def _upload_scan(self) -> None:
        user = self._get_current_user()
        if user is None or self._current_template is None:
            return
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Blank Stationery Scan",
            str(Path.home()),
            "Image Files (*.png *.jpg *.jpeg)",
        )
        if not chosen:
            return
        try:
            stored = self.template_service.store_reference_scan(user, Path(chosen))
            self._current_template.reference_image_path = str(stored)
            self.canvas.set_scan_image(str(stored))
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Scan Upload Failed", str(exc))

    def _save_draft(self) -> None:
        user = self._get_current_user()
        if user is None or self._current_template is None:
            return
        self._current_template.fields = self.canvas.get_fields()
        try:
            saved = self.template_service.save_template_draft(user, self._current_template)
            self.load_template(saved)
            QMessageBox.information(self, "Draft Saved", f"Saved '{saved.template_name}' (v{saved.version_number}).")
        except (PermissionDeniedError, TemplateError, ValueError) as exc:
            QMessageBox.warning(self, "Save Failed", str(exc))

    def _duplicate_template(self) -> None:
        user = self._get_current_user()
        if user is None or self._current_template is None or self._current_template.id is None:
            return
        try:
            dup = self.template_service.duplicate_template(user, self._current_template.id)
            self.load_template(dup)
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Duplicate Failed", str(exc))

    def _approve_template(self) -> None:
        user = self._get_current_user()
        if user is None or self._current_template is None or self._current_template.id is None:
            return
        self._current_template.fields = self.canvas.get_fields()
        try:
            if self._current_template.status == "draft":
                self.template_service.save_template_draft(user, self._current_template)
            approved = self.template_service.approve_template(user, self._current_template.id)
            self.load_template(approved)
        except (PermissionDeniedError, TemplateError, ValueError) as exc:
            QMessageBox.warning(self, "Approve Failed", str(exc))

    def _activate_template(self) -> None:
        user = self._get_current_user()
        if user is None or self._current_template is None or self._current_template.id is None:
            return
        try:
            activated = self.template_service.activate_template(user, self._current_template.id)
            self.load_template(activated)
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Activate Failed", str(exc))

    def _archive_template(self) -> None:
        user = self._get_current_user()
        if user is None or self._current_template is None or self._current_template.id is None:
            return
        try:
            archived = self.template_service.archive_template(user, self._current_template.id)
            self.load_template(archived)
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Archive Failed", str(exc))

    def _request_test_print(self) -> None:
        if self._current_template is None or self._on_test_print_requested is None:
            return
        self._current_template.fields = self.canvas.get_fields()
        self._on_test_print_requested(self._current_template)

    # ------------------------------------------------------------------
    # Field actions
    # ------------------------------------------------------------------
    def _unique_field_key(self, base_key: str) -> str:
        existing = {f.field_key for f in self.canvas.get_fields()}
        if base_key not in existing:
            return base_key
        counter = 2
        while f"{base_key}_{counter}" in existing:
            counter += 1
        return f"{base_key}_{counter}"

    def _add_selected_palette_field(self) -> None:
        if self._current_template is None or self.canvas.is_read_only:
            return
        item = self.palette_list.currentItem()
        if item is None:
            return
        base_key = str(item.data(Qt.ItemDataRole.UserRole))
        defn = next(d for d in REUSABLE_FIELDS if d.field_key == base_key)
        key = self._unique_field_key(base_key)
        spec = TemplateFieldSpec(
            field_key=key,
            display_label=defn.display_label,
            field_type="data",
            x_mm=10.0,
            y_mm=10.0,
            width_mm=defn.default_width_mm,
            height_mm=defn.default_height_mm,
            sample_text=defn.default_sample,
            z_order=len(self.canvas.get_fields()),
        )
        self.canvas.add_field(spec)

    def _add_static_text_field(self) -> None:
        if self._current_template is None or self.canvas.is_read_only:
            return
        key = self._unique_field_key(f"text_{uuid.uuid4().hex[:4]}")
        spec = TemplateFieldSpec(
            field_key=key,
            display_label="Custom Text",
            field_type="static_text",
            x_mm=10.0,
            y_mm=10.0,
            width_mm=40.0,
            height_mm=7.0,
            sample_text="Custom Text",
            z_order=len(self.canvas.get_fields()),
        )
        self.canvas.add_field(spec)

    def copy_selected_field(self) -> None:
        key = self.canvas.selected_field_key()
        if key:
            self._clipboard_field = self.canvas.get_field(key)

    def paste_field(self) -> None:
        if self._clipboard_field is None or self.canvas.is_read_only:
            return
        base_key = self._clipboard_field.field_key.split("_copy")[0]
        new_key = self._unique_field_key(f"{base_key}_copy")
        pasted = self._clipboard_field.clone(new_key=new_key, offset_mm=3.0)
        pasted.z_order = len(self.canvas.get_fields())
        self.canvas.add_field(pasted)

    def duplicate_selected_field(self) -> None:
        key = self.canvas.selected_field_key()
        if not key or self.canvas.is_read_only:
            return
        src = self.canvas.get_field(key)
        if src is None:
            return
        new_key = self._unique_field_key(f"{key}_copy")
        dup = src.clone(new_key=new_key, offset_mm=3.0)
        dup.z_order = len(self.canvas.get_fields())
        self.canvas.add_field(dup)

    def delete_selected_field(self) -> None:
        key = self.canvas.selected_field_key()
        if key and not self.canvas.is_read_only:
            self.canvas.delete_field(key)

    # ------------------------------------------------------------------
    # Sync handlers
    # ------------------------------------------------------------------
    def _toggle_scan(self, checked: bool) -> None:
        self.canvas.show_scan = checked
        self.canvas.viewport().update()

    def _rotate_scan(self, delta_deg: int) -> None:
        if self._current_template is None or self.canvas.is_read_only:
            return
        new_angle = (self._current_template.scan_rotation_deg + delta_deg) % 360
        self._set_scan_rotation(new_angle)

    def _set_scan_rotation(self, angle_deg: int) -> None:
        if self._current_template is None or self.canvas.is_read_only:
            return
        normalized = int(angle_deg) % 360
        self._current_template.scan_rotation_deg = normalized
        self.canvas.set_scan_rotation(normalized)
        self.scan_rot_label.setText(f"Scan: {normalized}°")

    def _toggle_grid(self, checked: bool) -> None:
        self.canvas.show_grid = checked
        self.canvas.viewport().update()

    def _toggle_snap(self, checked: bool) -> None:
        self.canvas.snap_to_grid = checked

    def _update_grid_spacing(self, value: float) -> None:
        self.canvas.grid_spacing_mm = float(value)
        self.canvas.viewport().update()

    def _sync_rulers(self) -> None:
        origin = self.canvas.origin_in_viewport()
        self.h_ruler.update_metrics(
            origin_px=origin.x(),
            zoom=self.canvas.zoom,
            length_mm=self.canvas.width_mm,
        )
        self.v_ruler.update_metrics(
            origin_px=origin.y(),
            zoom=self.canvas.zoom,
            length_mm=self.canvas.height_mm,
        )

    def _on_canvas_selection_changed(self, field_key: object) -> None:
        key = str(field_key) if field_key else None
        self._syncing_layers = True
        try:
            for i in range(self.layers_list.count()):
                item = self.layers_list.item(i)
                if item.data(Qt.ItemDataRole.UserRole) == key:
                    self.layers_list.setCurrentRow(i)
                    break
            else:
                self.layers_list.setCurrentRow(-1)
        finally:
            self._syncing_layers = False
        self._load_inspector_for_field(key)

    def _on_layer_row_changed(self, row: int) -> None:
        if self._syncing_layers or row < 0:
            return
        item = self.layers_list.item(row)
        if item is not None:
            self.canvas.select_field(str(item.data(Qt.ItemDataRole.UserRole)))

    def _on_canvas_fields_changed(self) -> None:
        self._refresh_layers_and_warnings()
        key = self.canvas.selected_field_key()
        self._load_inspector_for_field(key)

    def _refresh_layers_and_warnings(self) -> None:
        fields = self.canvas.get_fields()
        selected_key = self.canvas.selected_field_key()

        self._syncing_layers = True
        try:
            self.layers_list.clear()
            for f in fields:
                suffix = " (hidden)" if not f.is_visible else ""
                item = QListWidgetItem(f"{f.display_label}{suffix}")
                item.setData(Qt.ItemDataRole.UserRole, f.field_key)
                self.layers_list.addItem(item)
                if f.field_key == selected_key:
                    self.layers_list.setCurrentItem(item)
        finally:
            self._syncing_layers = False

        if self._current_template is None:
            self.warning_label.hide()
            return

        warnings = detect_boundary_warnings(
            self._current_template.width_mm,
            self._current_template.height_mm,
            fields,
        ) + detect_overlapping_fields(fields)

        warning_keys: set[str] = set()
        for w in warnings:
            warning_keys.update(w.field_keys)
        self.canvas.set_warning_keys(warning_keys)

        if warnings:
            self.warning_label.setText("Warnings: " + "  |  ".join(w.message for w in warnings[:4]))
            self.warning_label.show()
        else:
            self.warning_label.hide()

    def _load_inspector_for_field(self, field_key: str | None) -> None:
        if field_key is None:
            self._set_inspector_enabled(False)
            return
        spec = self.canvas.get_field(field_key)
        if spec is None:
            self._set_inspector_enabled(False)
            return

        self._updating_inspector = True
        try:
            self.prop_label.setText(spec.display_label)
            self.prop_x.setValue(spec.x_mm)
            self.prop_y.setValue(spec.y_mm)
            self.prop_w.setValue(spec.width_mm)
            self.prop_h.setValue(spec.height_mm)
            self.prop_font.setCurrentText(spec.font_family)
            self.prop_font_size.setValue(spec.font_size_pt)
            self.prop_bold.setChecked(spec.is_bold)
            self.prop_italic.setChecked(spec.is_italic)
            self.prop_rotation.setCurrentIndex(max(0, self.prop_rotation.findData(spec.rotation_deg)))
            self.prop_h_align.setCurrentIndex(max(0, self.prop_h_align.findData(spec.horizontal_alignment)))
            self.prop_v_align.setCurrentIndex(max(0, self.prop_v_align.findData(spec.vertical_alignment)))
            self.prop_wrap.setCurrentIndex(max(0, self.prop_wrap.findData(spec.wrap_mode)))
            self.prop_max_lines.setValue(spec.max_lines or 0)
            self.prop_line_spacing.setValue(spec.line_spacing)
            self.prop_visible.setChecked(spec.is_visible)
            self.prop_condition.setCurrentIndex(
                max(0, self.prop_condition.findData(spec.visibility_condition))
            )
            self.prop_format.setText(spec.format_pattern)
            self.prop_sample.setText(spec.sample_text)
        finally:
            self._updating_inspector = False

        self._set_inspector_enabled(True)

    def _apply_inspector_changes(self) -> None:
        if self._updating_inspector or self.canvas.is_read_only:
            return
        key = self.canvas.selected_field_key()
        if not key:
            return
        current = self.canvas.get_field(key)
        if current is None:
            return

        updated = current.clone()
        updated.display_label = self.prop_label.text().strip() or current.display_label
        updated.x_mm = round(float(self.prop_x.value()), 2)
        updated.y_mm = round(float(self.prop_y.value()), 2)
        updated.width_mm = round(float(self.prop_w.value()), 2)
        updated.height_mm = round(float(self.prop_h.value()), 2)
        updated.font_family = self.prop_font.currentText().strip() or "Segoe UI"
        updated.font_size_pt = round(float(self.prop_font_size.value()), 1)
        updated.is_bold = self.prop_bold.isChecked()
        updated.is_italic = self.prop_italic.isChecked()
        updated.rotation_deg = int(self.prop_rotation.currentData() or 0)
        updated.horizontal_alignment = str(self.prop_h_align.currentData())
        updated.vertical_alignment = str(self.prop_v_align.currentData())
        updated.wrap_mode = str(self.prop_wrap.currentData())
        ml = int(self.prop_max_lines.value())
        updated.max_lines = ml if ml > 0 else None
        updated.line_spacing = round(float(self.prop_line_spacing.value()), 2)
        updated.is_visible = self.prop_visible.isChecked()
        updated.visibility_condition = str(self.prop_condition.currentData() or "always")
        updated.format_pattern = self.prop_format.text()
        updated.sample_text = self.prop_sample.text()

        if updated != current:
            self.canvas.update_field_properties(updated)
