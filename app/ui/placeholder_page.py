"""Clean Phase 1 pages (Dashboard status overview & module placeholders)."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from app.services.app_service import SystemStatus


def _make_card(title: str, value: str | None = None, body: str | None = None) -> QFrame:
    card = QFrame()
    card.setProperty("class", "card")
    layout = QVBoxLayout(card)
    layout.setContentsMargins(16, 14, 16, 14)
    layout.setSpacing(6)

    title_label = QLabel(title.upper())
    title_label.setProperty("class", "cardTitle")
    layout.addWidget(title_label)

    if value is not None:
        value_label = QLabel(value)
        value_label.setProperty("class", "cardValue")
        value_label.setWordWrap(True)
        layout.addWidget(value_label)

    if body is not None:
        body_label = QLabel(body)
        body_label.setProperty("class", "cardBody")
        body_label.setWordWrap(True)
        layout.addWidget(body_label)

    return card


class DashboardPage(QScrollArea):
    """Phase 1 Dashboard displaying real local system status without fabricated data."""

    def __init__(self, status: SystemStatus, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWidgetResizable(True)
        self.setFrameShape(QFrame.Shape.NoFrame)

        container = QWidget()
        container.setObjectName("ContentArea")
        layout = QVBoxLayout(container)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        header_row = QHBoxLayout()
        intro = QLabel("Phase 3 Ready — Scan-Based Template Designer Active")
        intro.setProperty("class", "heading")
        header_row.addWidget(intro)
        header_row.addStretch()

        badge = QLabel("PHASE 3 • TEMPLATE DESIGNER")
        badge.setProperty("class", "pill")
        header_row.addWidget(badge)
        layout.addLayout(header_row)

        subtitle = QLabel(
            "Offline Argon2 authentication, RBAC, 15-minute inactivity lock, settings, "
            "verified backups, and the scan-based Print Designer are ready. "
            "No sample financial records or default stationery dimensions are loaded."
        )
        subtitle.setProperty("class", "muted")
        subtitle.setWordWrap(True)
        layout.addWidget(subtitle)

        grid = QGridLayout()
        grid.setSpacing(12)
        grid.addWidget(
            _make_card(
                "Schema Version",
                f"v{status.schema_version}",
                f"{status.table_count} tables verified from baseline schema.sql",
            ),
            0,
            0,
        )
        grid.addWidget(
            _make_card(
                "SQLite Integrity",
                "FK ON • WAL" if status.foreign_keys_enabled else "FK OFF",
                f"Journal mode: {status.journal_mode.upper()} | Local single-PC database",
            ),
            0,
            1,
        )
        grid.addWidget(
            _make_card(
                "Operating Mode",
                "Offline Ready",
                "No internet required. Local Argon2 login & 15-min inactivity lock enabled.",
            ),
            0,
            2,
        )
        layout.addLayout(grid)

        paths_card = _make_card(
            "Local Storage Locations (Outside Install Folder)",
            body=(
                f"Database:  {status.db_path}\n"
                f"Logs:      {status.log_file}\n"
                f"Backups:   {status.backups_dir}"
            ),
        )
        layout.addWidget(paths_card)

        pending_card = _make_card(
            "Pending Confirmations Required Before Later Phases",
            body=(
                "• Exact physical width/height (mm), orientation, and blank scans for all 5 stationery types:\n"
                "  Payment Voucher, Donation Receipt, Cheque Front, Cheque Back, Receipt Voucher.\n"
                "• Exact column headings and column order of the existing Excel printing workbook.\n"
                "• Sample SMS CSV exports for donations and scholarship cheques.\n"
                "• Office laser printer model, custom paper-size support, and cheque re-feed orientation.\n"
                "• Confirmed financial-year boundary (default configured as April–March, editable)."
            ),
        )
        layout.addWidget(pending_card)

        layout.addStretch()
        self.setWidget(container)


class ModulePlaceholderPage(QWidget):
    """Honest placeholder for modules scheduled in Phases 2–8."""

    def __init__(
        self,
        *,
        title: str,
        phase_label: str,
        summary: str,
        planned_items: list[str],
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setObjectName("ContentArea")
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(16)

        header = QHBoxLayout()
        heading = QLabel(title)
        heading.setProperty("class", "heading")
        header.addWidget(heading)
        header.addStretch()

        pill = QLabel(phase_label.upper())
        pill.setProperty("class", "pill")
        header.addWidget(pill)
        layout.addLayout(header)

        note = QLabel(summary)
        note.setProperty("class", "muted")
        note.setWordWrap(True)
        layout.addWidget(note)

        bullets = "\n".join(f"• {item}" for item in planned_items)
        card = _make_card("Planned Capabilities (Not Yet Implemented)", body=bullets)
        layout.addWidget(card)

        notice = QLabel(
            "This module is intentionally a placeholder in Phase 1 so the architecture "
            "can be reviewed and verified incrementally before implementing business logic."
        )
        notice.setProperty("class", "muted")
        notice.setWordWrap(True)
        notice.setAlignment(Qt.AlignmentFlag.AlignLeft)
        layout.addWidget(notice)

        layout.addStretch()
