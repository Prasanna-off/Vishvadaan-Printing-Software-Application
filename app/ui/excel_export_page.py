"""Dedicated Export for Excel Printing UI (Phase 8.1)."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QDate, Qt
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
    QInputDialog,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from app.core.permissions import PERM_DATA_READ, PERM_DATA_WRITE, AuthenticatedUser
from app.services.excel_export_service import (
    AVAILABLE_EXPORT_FIELDS,
    EXPORT_TYPES,
    ExcelExportService,
    ExportColumnMapping,
    ExportPreviewResult,
)


class ExcelExportPage(QWidget):
    """Operational CSV export for the trust's existing Excel printing workbook."""

    def __init__(
        self,
        *,
        export_service: ExcelExportService,
        get_current_user: Callable[[], AuthenticatedUser | None],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        self.export_service = export_service
        self._get_current_user = get_current_user
        self._last_preview: ExportPreviewResult | None = None

        root = QVBoxLayout(self)
        root.setContentsMargins(16, 12, 16, 12)
        root.setSpacing(10)

        note = QLabel(
            "Export operational data as UTF-8 with BOM CSV for your existing Excel printing workbook. "
            "Configure and save column-mapping profiles to match your workbook's exact column headings."
        )
        note.setProperty("class", "infoBanner")
        note.setWordWrap(True)
        root.addWidget(note)

        top_card = QFrame()
        top_card.setProperty("class", "card")
        grid = QGridLayout(top_card)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setSpacing(6)

        self.type_combo = QComboBox()
        for code, lbl in EXPORT_TYPES:
            self.type_combo.addItem(lbl, code)
        self.type_combo.currentIndexChanged.connect(self._on_type_changed)
        grid.addWidget(QLabel("Export Type:"), 0, 0)
        grid.addWidget(self.type_combo, 0, 1)

        self.profile_combo = QComboBox()
        self.profile_combo.currentIndexChanged.connect(self._apply_selected_profile)
        grid.addWidget(QLabel("Saved Profile:"), 0, 2)
        grid.addWidget(self.profile_combo, 0, 3)

        self.save_profile_btn = QPushButton("Save Profile...")
        self.save_profile_btn.setProperty("class", "secondaryBtn")
        self.save_profile_btn.clicked.connect(self._save_profile)
        grid.addWidget(self.save_profile_btn, 0, 4)

        self.use_dates_check = QCheckBox("Date Range")
        self.from_date = QDateEdit(QDate(QDate.currentDate().year(), 4, 1))
        self.from_date.setCalendarPopup(True)
        self.from_date.setDisplayFormat("dd-MM-yyyy")
        self.to_date = QDateEdit(QDate.currentDate())
        self.to_date.setCalendarPopup(True)
        self.to_date.setDisplayFormat("dd-MM-yyyy")
        grid.addWidget(self.use_dates_check, 1, 0)
        grid.addWidget(self.from_date, 1, 1)
        grid.addWidget(self.to_date, 1, 2)

        preview_btn = QPushButton("Preview Export")
        preview_btn.setProperty("class", "secondaryBtn")
        preview_btn.clicked.connect(self._preview_export)
        export_btn = QPushButton("Save CSV (UTF-8 BOM)...")
        export_btn.setProperty("class", "primaryBtn")
        export_btn.clicked.connect(self._save_csv)
        grid.addWidget(preview_btn, 1, 3)
        grid.addWidget(export_btn, 1, 4)
        root.addWidget(top_card)

        mid = QHBoxLayout()
        col_box = QFrame()
        col_box.setProperty("class", "card")
        col_box.setMaximumWidth(270)
        cl = QVBoxLayout(col_box)
        cl.setContentsMargins(10, 10, 10, 10)
        cl.addWidget(QLabel("COLUMNS (CHECK TO INCLUDE)"))
        self.columns_list = QListWidget()
        cl.addWidget(self.columns_list, 1)
        mid.addWidget(col_box)

        self.preview_table = QTableWidget(0, 0)
        self.preview_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.preview_table.setAlternatingRowColors(True)
        self.preview_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        self.preview_table.horizontalHeader().setStretchLastSection(True)
        mid.addWidget(self.preview_table, 1)
        root.addLayout(mid, 1)

        self.status_label = QLabel("Select export type and columns, then click 'Preview Export'.")
        self.status_label.setProperty("class", "muted")
        root.addWidget(self.status_label)

        self.hist_table = QTableWidget(0, 5)
        self.hist_table.setHorizontalHeaderLabels(["Exported (UTC)", "Type", "File", "Rows", "User"])
        self.hist_table.setMaximumHeight(130)
        self.hist_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.hist_table.horizontalHeader().setStretchLastSection(True)
        root.addWidget(self.hist_table)

        self._populate_columns()

    def refresh_all(self) -> None:
        user = self._get_current_user()
        if user is None or not user.has_permission(PERM_DATA_READ):
            return
        self.save_profile_btn.setEnabled(user.has_permission(PERM_DATA_WRITE))
        self._reload_profiles(user)
        self._reload_history(user)

    def _on_type_changed(self) -> None:
        self._populate_columns()
        user = self._get_current_user()
        if user is not None:
            self._reload_profiles(user)

    def _populate_columns(self) -> None:
        etype = str(self.type_combo.currentData())
        self.columns_list.clear()
        for src_key, label in AVAILABLE_EXPORT_FIELDS.get(etype, ()):
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, src_key)
            item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
            item.setCheckState(Qt.CheckState.Checked)
            self.columns_list.addItem(item)

    def _selected_columns(self) -> list[ExportColumnMapping]:
        cols: list[ExportColumnMapping] = []
        for i in range(self.columns_list.count()):
            it = self.columns_list.item(i)
            if it.checkState() == Qt.CheckState.Checked:
                cols.append(
                    ExportColumnMapping(
                        source_field=str(it.data(Qt.ItemDataRole.UserRole)),
                        target_heading=it.text(),
                    )
                )
        return cols

    def _reload_profiles(self, user: AuthenticatedUser) -> None:
        etype = str(self.type_combo.currentData())
        profiles = self.export_service.list_profiles(user, export_type=etype)
        self.profile_combo.clear()
        self.profile_combo.addItem("(Custom / Default Columns)", None)
        for p in profiles:
            self.profile_combo.addItem(p.profile_name, p)

    def _apply_selected_profile(self) -> None:
        prof = self.profile_combo.currentData()
        if prof is None:
            return
        selected_keys = {c.source_field for c in prof.columns}
        for i in range(self.columns_list.count()):
            it = self.columns_list.item(i)
            key = str(it.data(Qt.ItemDataRole.UserRole))
            it.setCheckState(Qt.CheckState.Checked if key in selected_keys else Qt.CheckState.Unchecked)

    def _save_profile(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        cols = self._selected_columns()
        if not cols:
            QMessageBox.warning(self, "No Columns", "Check at least one column to save.")
            return
        name, ok = QInputDialog.getText(self, "Save Export Profile", "Profile name:")
        if not ok or not name.strip():
            return
        self.export_service.save_profile(
            user,
            profile_name=name.strip(),
            export_type=str(self.type_combo.currentData()),
            columns=cols,
        )
        self._reload_profiles(user)

    def _preview_export(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        cols = self._selected_columns()
        if not cols:
            QMessageBox.warning(self, "No Columns", "Select at least one column.")
            return
        dfrom = self.from_date.date().toString("yyyy-MM-dd") if self.use_dates_check.isChecked() else None
        dto = self.to_date.date().toString("yyyy-MM-dd") if self.use_dates_check.isChecked() else None
        prev = self.export_service.build_preview(
            user,
            export_type=str(self.type_combo.currentData()),
            columns=cols,
            date_from=dfrom,
            date_to=dto,
        )
        self._last_preview = prev
        self.preview_table.setColumnCount(len(prev.headers))
        self.preview_table.setHorizontalHeaderLabels(prev.headers)
        self.preview_table.setRowCount(len(prev.rows))
        for r_idx, row in enumerate(prev.rows):
            for c_idx, val in enumerate(row):
                self.preview_table.setItem(r_idx, c_idx, QTableWidgetItem(val))
        self.status_label.setText(f"Preview ready: {len(prev.rows)} row(s), {len(prev.headers)} column(s).")

    def _save_csv(self) -> None:
        user = self._get_current_user()
        if user is None:
            return
        if self._last_preview is None:
            self._preview_export()
        if self._last_preview is None:
            return
        dest, _ = QFileDialog.getSaveFileName(
            self, "Save Excel Printing CSV", f"{self._last_preview.export_type}.csv", "CSV Files (*.csv)"
        )
        if not dest:
            return
        prof = self.profile_combo.currentData()
        self.export_service.export_csv(
            user,
            self._last_preview,
            Path(dest),
            profile_id=prof.id if prof is not None else None,
        )
        self._reload_history(user)
        QMessageBox.information(
            self,
            "Export Complete",
            f"Exported {len(self._last_preview.rows)} row(s) to:\n{dest}",
        )

    def _reload_history(self, user: AuthenticatedUser) -> None:
        rows = self.export_service.list_export_history(user)
        self.hist_table.setRowCount(len(rows))
        for i, e in enumerate(rows):
            self.hist_table.setItem(i, 0, QTableWidgetItem(e.exported_at))
            self.hist_table.setItem(i, 1, QTableWidgetItem(e.document_type))
            self.hist_table.setItem(i, 2, QTableWidgetItem(e.file_name))
            self.hist_table.setItem(i, 3, QTableWidgetItem(str(e.row_count)))
            self.hist_table.setItem(i, 4, QTableWidgetItem(e.exported_by_name or "-"))
