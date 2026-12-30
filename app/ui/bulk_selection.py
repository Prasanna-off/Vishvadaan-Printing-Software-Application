"""Reusable bulk-selection and bulk-action UI helpers for table pages."""

from __future__ import annotations

from typing import Callable

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QWidget,
)

from app.services.financial_integration_service import BulkResult


def make_checkbox_item(record_id: int) -> QTableWidgetItem:
    """Return a checkable QTableWidgetItem storing record_id in UserRole."""
    item = QTableWidgetItem()
    item.setFlags(Qt.ItemFlag.ItemIsUserCheckable | Qt.ItemFlag.ItemIsEnabled | Qt.ItemFlag.ItemIsSelectable)
    item.setCheckState(Qt.CheckState.Unchecked)
    item.setData(Qt.ItemDataRole.UserRole, int(record_id))
    return item


def get_checked_ids(table: QTableWidget) -> list[int]:
    """Return record IDs for all checked rows in column 0."""
    ids: list[int] = []
    for row in range(table.rowCount()):
        item = table.item(row, 0)
        if item is not None and item.checkState() == Qt.CheckState.Checked:
            val = item.data(Qt.ItemDataRole.UserRole)
            if val is not None:
                ids.append(int(val))
    return ids


def set_all_checked(table: QTableWidget, checked: bool) -> None:
    """Check or uncheck all currently visible/filtered rows in column 0."""
    state = Qt.CheckState.Checked if checked else Qt.CheckState.Unchecked
    table.blockSignals(True)
    try:
        for row in range(table.rowCount()):
            item = table.item(row, 0)
            if item is not None:
                item.setCheckState(state)
    finally:
        table.blockSignals(False)


def build_bulk_bar(
    table: QTableWidget,
    actions: list[tuple[str, str, Callable[[], None]]],
    parent: QWidget | None = None,
) -> tuple[QWidget, QLabel]:
    """Build a compact bulk-action toolbar with Select All, Deselect All, count, and action buttons."""
    bar = QWidget(parent)
    layout = QHBoxLayout(bar)
    layout.setContentsMargins(0, 4, 0, 4)
    layout.setSpacing(6)

    sel_all = QPushButton("Select All")
    sel_all.setProperty("class", "secondaryBtn")
    desel_all = QPushButton("Deselect All")
    desel_all.setProperty("class", "secondaryBtn")
    count_lbl = QLabel("0 selected")

    def _update_count() -> None:
        n = len(get_checked_ids(table))
        count_lbl.setText(f"{n} selected")

    sel_all.clicked.connect(lambda: (set_all_checked(table, True), _update_count()))
    desel_all.clicked.connect(lambda: (set_all_checked(table, False), _update_count()))
    table.itemChanged.connect(lambda _item: _update_count())

    layout.addWidget(sel_all)
    layout.addWidget(desel_all)
    layout.addWidget(count_lbl)
    layout.addSpacing(8)
    for label, css_class, callback in actions:
        btn = QPushButton(label)
        btn.setProperty("class", css_class)
        btn.clicked.connect(callback)
        layout.addWidget(btn)
    layout.addStretch(1)
    return bar, count_lbl


def confirm_bulk_action(parent: QWidget, action_name: str, ids: list[int]) -> bool:
    if not ids:
        QMessageBox.information(parent, "No Selection", "Please select at least one row.")
        return False
    reply = QMessageBox.question(
        parent,
        f"Confirm {action_name}",
        f"{action_name} {len(ids)} selected record(s)?\n\nProtected or ineligible records will be skipped.",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return reply == QMessageBox.StandardButton.Yes


def show_bulk_summary(parent: QWidget, action_name: str, result: BulkResult) -> None:
    QMessageBox.information(parent, f"{action_name} Summary", result.summary_text(action_name))
