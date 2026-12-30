"""Dialogs for creating new stationery templates and browsing version history."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QAbstractItemView,
    QComboBox,
    QDialog,
    QFileDialog,
    QFormLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import AuthenticatedUser, PermissionDeniedError
from app.domain.templates import (
    KNOWN_STATIONERY_DIMENSIONS_MM,
    STATIONERY_TYPES,
    PrintTemplateSpec,
)
from app.services.template_service import TemplateError, TemplateService


class NewTemplateDialog(QDialog):
    """Create a new draft template — NEVER invents default stationery dimensions."""

    def __init__(
        self,
        template_service: TemplateService,
        actor: AuthenticatedUser,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.template_service = template_service
        self.actor = actor
        self.created_template: PrintTemplateSpec | None = None
        self._selected_scan_source: Path | None = None

        self.setWindowTitle("New Stationery Template")
        self.setModal(True)
        self.setFixedWidth(520)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 18, 20, 18)
        layout.setSpacing(12)

        info = QLabel(
            "Measure the actual blank stationery in millimetres. No default A4 or "
            "guessed dimensions are filled in."
        )
        info.setProperty("class", "infoBanner")
        info.setWordWrap(True)
        layout.addWidget(info)

        form = QFormLayout()
        form.setSpacing(8)

        self.name_input = QLineEdit()
        self.name_input.setPlaceholderText("e.g. Trust Payment Voucher (2026)")
        form.addRow("Template Name *", self.name_input)

        self.type_combo = QComboBox()
        for code, label in STATIONERY_TYPES:
            self.type_combo.addItem(label, code)
        self.type_combo.currentIndexChanged.connect(self._update_dim_hint)
        form.addRow("Stationery Layout *", self.type_combo)

        dim_row = QHBoxLayout()
        self.width_input = QLineEdit()
        self.width_input.setPlaceholderText("Width (mm)")
        self.height_input = QLineEdit()
        self.height_input.setPlaceholderText("Height (mm)")
        dim_row.addWidget(self.width_input)
        dim_row.addWidget(QLabel("×"))
        dim_row.addWidget(self.height_input)
        dim_row.addWidget(QLabel("mm"))
        form.addRow("Paper Dimensions *", dim_row)

        self.dim_hint = QLabel("")
        self.dim_hint.setProperty("class", "muted")
        self.dim_hint.setWordWrap(True)
        form.addRow("", self.dim_hint)
        self._update_dim_hint()

        self.orientation_combo = QComboBox()
        self.orientation_combo.addItem("Portrait", "portrait")
        self.orientation_combo.addItem("Landscape", "landscape")
        form.addRow("Orientation *", self.orientation_combo)

        scan_row = QHBoxLayout()
        self.scan_path_label = QLineEdit()
        self.scan_path_label.setReadOnly(True)
        self.scan_path_label.setPlaceholderText("Optional blank scan (PNG, JPG, JPEG)")
        browse_btn = QPushButton("Upload Scan...")
        browse_btn.setProperty("class", "secondaryBtn")
        browse_btn.clicked.connect(self._browse_scan)
        scan_row.addWidget(self.scan_path_label, 1)
        scan_row.addWidget(browse_btn)
        form.addRow("Reference Scan", scan_row)

        self.notes_input = QTextEdit()
        self.notes_input.setFixedHeight(56)
        self.notes_input.setPlaceholderText("Optional measurement or booklet notes")
        form.addRow("Notes", self.notes_input)

        layout.addLayout(form)

        # Thumbnail preview
        self.preview_label = QLabel("No scan selected")
        self.preview_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview_label.setFixedHeight(140)
        self.preview_label.setStyleSheet(
            "border: 1px dashed #475569; border-radius: 6px; color: #94a3b8; background: transparent;"
        )
        layout.addWidget(self.preview_label)

        btn_row = QHBoxLayout()
        btn_row.addStretch()
        cancel_btn = QPushButton("Cancel")
        cancel_btn.setProperty("class", "secondaryBtn")
        cancel_btn.clicked.connect(self.reject)
        create_btn = QPushButton("Create Draft Template")
        create_btn.setProperty("class", "primaryBtn")
        create_btn.clicked.connect(self._handle_create)
        btn_row.addWidget(cancel_btn)
        btn_row.addWidget(create_btn)
        layout.addLayout(btn_row)

        root_ref = self.preview_label  # noqa: F841

    def _update_dim_hint(self) -> None:
        code = str(self.type_combo.currentData())
        dims = KNOWN_STATIONERY_DIMENSIONS_MM.get(code)
        if dims:
            self.dim_hint.setText(
                f"Reference measurement for this stationery: {dims[0]:g} × {dims[1]:g} mm. "
                "Enter the actual measured width and height above."
            )
        else:
            self.dim_hint.setText("")

    def _browse_scan(self) -> None:
        chosen, _ = QFileDialog.getOpenFileName(
            self,
            "Select Blank Stationery Scan",
            str(Path.home()),
            "Image Files (*.png *.jpg *.jpeg)",
        )
        if not chosen:
            return
        path = Path(chosen)
        pix = QPixmap(str(path))
        if pix.isNull():
            QMessageBox.warning(self, "Invalid Image", "Could not preview the selected image file.")
            return
        self._selected_scan_source = path
        self.scan_path_label.setText(str(path))
        scaled = pix.scaled(
            440,
            130,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.preview_label.setPixmap(scaled)

    def _handle_create(self) -> None:
        try:
            width_mm = float(self.width_input.text().strip())
            height_mm = float(self.height_input.text().strip())
        except ValueError:
            QMessageBox.warning(
                self,
                "Dimensions Required",
                "Enter valid numeric paper width and height in millimetres (e.g. 210 and 95).",
            )
            return

        stored_scan_path: str | None = None
        try:
            if self._selected_scan_source is not None:
                stored_scan_path = str(
                    self.template_service.store_reference_scan(
                        self.actor, self._selected_scan_source
                    )
                )
            self.created_template = self.template_service.create_template(
                self.actor,
                template_name=self.name_input.text(),
                template_type=str(self.type_combo.currentData()),
                width_mm=width_mm,
                height_mm=height_mm,
                orientation=str(self.orientation_combo.currentData()),
                reference_image_path=stored_scan_path,
                notes=self.notes_input.toPlainText(),
            )
            self.accept()
        except (PermissionDeniedError, TemplateError, ValueError) as exc:
            QMessageBox.warning(self, "Could Not Create Template", str(exc))


class TemplateLibraryDialog(QDialog):
    """Browse all stationery templates and version history."""

    def __init__(
        self,
        template_service: TemplateService,
        actor: AuthenticatedUser,
        *,
        can_manage: bool,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.template_service = template_service
        self.actor = actor
        self.can_manage = can_manage
        self.selected_template_id: int | None = None
        self._templates: list[PrintTemplateSpec] = []

        self.setWindowTitle("Stationery Template Library & Version History")
        self.setModal(True)
        self.resize(840, 460)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(16, 16, 16, 16)
        layout.setSpacing(10)

        filter_row = QHBoxLayout()
        filter_row.addWidget(QLabel("Filter by type:"))
        self.type_filter = QComboBox()
        self.type_filter.addItem("All Stationery Types", None)
        for code, label in STATIONERY_TYPES:
            self.type_filter.addItem(label, code)
        self.type_filter.currentIndexChanged.connect(self._reload)
        filter_row.addWidget(self.type_filter)
        filter_row.addStretch()
        layout.addLayout(filter_row)

        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(
            ["Stationery Type", "Name", "Version", "Dimensions (mm)", "Status", "Active"]
        )
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setAlternatingRowColors(True)
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.doubleClicked.connect(self._open_selected)
        layout.addWidget(self.table, 1)

        btn_row = QHBoxLayout()
        self.dup_btn = QPushButton("Duplicate as Draft")
        self.dup_btn.setProperty("class", "secondaryBtn")
        self.dup_btn.setEnabled(can_manage)
        self.dup_btn.clicked.connect(self._duplicate_selected)

        self.approve_btn = QPushButton("Approve")
        self.approve_btn.setProperty("class", "secondaryBtn")
        self.approve_btn.setEnabled(can_manage)
        self.approve_btn.clicked.connect(self._approve_selected)

        self.activate_btn = QPushButton("Activate")
        self.activate_btn.setProperty("class", "secondaryBtn")
        self.activate_btn.setEnabled(can_manage)
        self.activate_btn.clicked.connect(self._activate_selected)

        self.deactivate_btn = QPushButton("Deactivate")
        self.deactivate_btn.setProperty("class", "secondaryBtn")
        self.deactivate_btn.setEnabled(can_manage)
        self.deactivate_btn.clicked.connect(self._deactivate_selected)

        self.archive_btn = QPushButton("Archive")
        self.archive_btn.setProperty("class", "secondaryBtn")
        self.archive_btn.setEnabled(can_manage)
        self.archive_btn.clicked.connect(self._archive_selected)

        self.delete_btn = QPushButton("Delete")
        self.delete_btn.setProperty("class", "dangerBtn")
        self.delete_btn.setEnabled(can_manage)
        self.delete_btn.clicked.connect(self._delete_selected)

        btn_row.addWidget(self.dup_btn)
        btn_row.addWidget(self.approve_btn)
        btn_row.addWidget(self.activate_btn)
        btn_row.addWidget(self.deactivate_btn)
        btn_row.addWidget(self.archive_btn)
        btn_row.addWidget(self.delete_btn)
        btn_row.addStretch()

        open_btn = QPushButton("Open in Designer")
        open_btn.setProperty("class", "primaryBtn")
        open_btn.clicked.connect(self._open_selected)
        close_btn = QPushButton("Close")
        close_btn.setProperty("class", "secondaryBtn")
        close_btn.clicked.connect(self.reject)
        btn_row.addWidget(close_btn)
        btn_row.addWidget(open_btn)
        layout.addLayout(btn_row)

        self._reload()

    def _reload(self) -> None:
        t_type = self.type_filter.currentData()
        self._templates = self.template_service.list_templates(
            self.actor,
            template_type=str(t_type) if t_type else None,
            include_archived=True,
        )
        self.table.setRowCount(len(self._templates))
        for idx, t in enumerate(self._templates):
            self.table.setItem(idx, 0, QTableWidgetItem(t.type_display))
            self.table.setItem(idx, 1, QTableWidgetItem(t.template_name))
            self.table.setItem(idx, 2, QTableWidgetItem(f"v{t.version_number}"))
            self.table.setItem(
                idx,
                3,
                QTableWidgetItem(f"{t.width_mm:.1f} × {t.height_mm:.1f} ({t.orientation})"),
            )
            self.table.setItem(idx, 4, QTableWidgetItem(t.status.title()))
            self.table.setItem(idx, 5, QTableWidgetItem("ACTIVE" if t.is_active else ""))

    def _current(self) -> PrintTemplateSpec | None:
        row = self.table.currentRow()
        if 0 <= row < len(self._templates):
            return self._templates[row]
        QMessageBox.information(self, "Select Template", "Please select a template first.")
        return None

    def _open_selected(self) -> None:
        t = self._current()
        if t and t.id is not None:
            self.selected_template_id = t.id
            self.accept()

    def _duplicate_selected(self) -> None:
        t = self._current()
        if not t or t.id is None:
            return
        try:
            self.template_service.duplicate_template(self.actor, t.id)
            self._reload()
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Error", str(exc))

    def _approve_selected(self) -> None:
        t = self._current()
        if not t or t.id is None:
            return
        try:
            self.template_service.approve_template(self.actor, t.id)
            self._reload()
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Error", str(exc))

    def _activate_selected(self) -> None:
        t = self._current()
        if not t or t.id is None:
            return
        try:
            self.template_service.activate_template(self.actor, t.id)
            self._reload()
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Error", str(exc))

    def _deactivate_selected(self) -> None:
        t = self._current()
        if not t or t.id is None:
            return
        try:
            self.template_service.deactivate_template(self.actor, t.id)
            self._reload()
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Error", str(exc))

    def _archive_selected(self) -> None:
        t = self._current()
        if not t or t.id is None:
            return
        try:
            self.template_service.archive_template(self.actor, t.id)
            self._reload()
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Error", str(exc))

    def _delete_selected(self) -> None:
        t = self._current()
        if not t or t.id is None:
            return
        if t.is_active:
            QMessageBox.warning(
                self,
                "Active Template",
                f"'{t.template_name}' (v{t.version_number}) is currently ACTIVE.\n"
                "Deactivate or replace it before deleting.",
            )
            return

        job_count = self.template_service.count_print_jobs_for_template(t.id)
        if job_count > 0:
            QMessageBox.warning(
                self,
                "Cannot Delete Used Template",
                f"'{t.template_name}' (v{t.version_number}) is referenced by {job_count} print "
                "history record(s).\n\nUse Archive instead to preserve historical records.",
            )
            return

        reply = QMessageBox.warning(
            self,
            "Confirm Delete Template",
            f"Permanently delete template:\n'{t.template_name}' ({t.type_display}, v{t.version_number}, {t.status})?\n\n"
            "Any unreferenced scan copy stored for this template will also be removed.\n"
            "This action is recorded in the Audit Log.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        try:
            self.template_service.delete_template(self.actor, t.id)
            self._reload()
        except (PermissionDeniedError, TemplateError) as exc:
            QMessageBox.warning(self, "Could Not Delete Template", str(exc))
