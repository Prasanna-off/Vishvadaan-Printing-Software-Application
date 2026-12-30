"""Dark and light Qt Style Sheets (QSS) for Vishvadaan Printing Software.

Design direction (Docs/docs/UI_UX.md):
- Deep navy / charcoal with restrained muted gold accent in dark theme.
- Clean warm white / slate with subtle borders in light theme.
- Segoe UI typography and consistent spacing.
"""

from __future__ import annotations

import re

UI_SCALE_MIN = 0.80
UI_SCALE_MAX = 1.50
UI_SCALE_DEFAULT = 1.00
UI_SCALE_STEP = 0.10
UI_SCALE_PRESETS: tuple[float, ...] = (0.80, 0.90, 1.00, 1.10, 1.20, 1.30, 1.40, 1.50)


def clamp_ui_scale(scale: float) -> float:
    """Clamp UI scale factor to supported [0.80, 1.50] range."""
    return round(max(UI_SCALE_MIN, min(UI_SCALE_MAX, float(scale))), 2)


def _scale_qss(qss: str, scale: float) -> str:
    """Scale pt and px numeric values in a QSS stylesheet proportionally."""
    factor = clamp_ui_scale(scale)
    if abs(factor - 1.0) < 1e-4:
        return qss

    def _repl(match: re.Match[str]) -> str:
        val = float(match.group(1))
        unit = match.group(2)
        if unit == "pt":
            scaled = max(6.0, round(val * factor, 1))
            return f"{scaled:g}pt"
        scaled_px = max(1, round(val * factor))
        return f"{scaled_px}px"

    return re.sub(r"(\d+(?:\.\d+)?)(pt|px)\b", _repl, qss)

DARK_QSS = """
QWidget {
    background-color: #111827;
    color: #e5e7eb;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 10pt;
}

QMainWindow {
    background-color: #0b1220;
}

#Sidebar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #022c22, stop:1 #064e3b);
    border-right: 1px solid #065f46;
}

#BrandTitle {
    color: #ecfdf5;
    font-size: 13pt;
    font-weight: 700;
    background: transparent;
}

#BrandSubtitle {
    color: #34d399;
    font-size: 8.5pt;
    font-weight: 600;
    letter-spacing: 0.5px;
    background: transparent;
}

QPushButton#SidebarToggle {
    background-color: #065f46;
    color: #d1fae5;
    border: 1px solid #047857;
    border-radius: 6px;
    padding: 6px;
    font-size: 11pt;
}
QPushButton#SidebarToggle:hover {
    border-color: #34d399;
    color: #ffffff;
}

QPushButton[class="navItem"] {
    background-color: transparent;
    color: #d1fae5;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 6px;
    text-align: left;
    padding: 10px 12px;
    font-size: 10pt;
}
QPushButton[class="navItem"]:hover {
    background-color: rgba(16, 185, 129, 0.16);
    color: #ffffff;
}
QPushButton[class="navItem"]:checked {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(16, 185, 129, 0.28), stop:1 rgba(5, 150, 105, 0.12));
    color: #ffffff;
    border-left: 3px solid #34d399;
    font-weight: 600;
}

#TopBar {
    background-color: #0f172a;
    border-bottom: 1px solid #243247;
}

#PageTitle {
    color: #f8fafc;
    font-size: 15pt;
    font-weight: 600;
    background: transparent;
}

QLineEdit#GlobalSearch {
    background-color: #162033;
    color: #e5e7eb;
    border: 1px solid #2a3950;
    border-radius: 6px;
    padding: 6px 10px;
}
QLineEdit#GlobalSearch:focus {
    border-color: #c9a24b;
}

#UserBadge {
    background-color: #162033;
    color: #cbd5e1;
    border: 1px solid #2a3950;
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 9pt;
}

QPushButton#ThemeToggle {
    background-color: #162033;
    color: #e5e7eb;
    border: 1px solid #c9a24b;
    border-radius: 6px;
    padding: 6px 12px;
    font-size: 9.5pt;
    font-weight: 600;
}
QPushButton#ThemeToggle:hover {
    background-color: #202e47;
}

#ContentArea {
    background-color: #111827;
}

QFrame[class="card"] {
    background-color: #162033;
    border: 1px solid #243247;
    border-radius: 8px;
}

QLabel[class="cardTitle"] {
    color: #c9a24b;
    font-size: 9pt;
    font-weight: 700;
    letter-spacing: 0.4px;
    background: transparent;
}

QLabel[class="cardValue"] {
    color: #f8fafc;
    font-size: 14pt;
    font-weight: 600;
    background: transparent;
}

QLabel[class="cardBody"] {
    color: #cbd5e1;
    font-size: 9.5pt;
    background: transparent;
}

QLabel[class="muted"] {
    color: #94a3b8;
    font-size: 9pt;
    background: transparent;
}

QLabel[class="heading"] {
    color: #f8fafc;
    font-size: 13pt;
    font-weight: 600;
    background: transparent;
}

QLabel[class="pill"] {
    background-color: #1f2d45;
    color: #c9a24b;
    border: 1px solid #354764;
    border-radius: 4px;
    padding: 2px 8px;
    font-size: 8.5pt;
    font-weight: 600;
}

QStatusBar {
    background-color: #0f172a;
    color: #94a3b8;
    border-top: 1px solid #243247;
    font-size: 8.5pt;
}
QStatusBar QLabel {
    background: transparent;
    color: #94a3b8;
    padding: 0 8px;
}

QDialog {
    background-color: #0f172a;
}

QLineEdit, QTextEdit, QComboBox, QSpinBox {
    background-color: #162033;
    color: #e5e7eb;
    border: 1px solid #2a3950;
    border-radius: 6px;
    padding: 6px 10px;
}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: #c9a24b;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    color: #64748b;
    background-color: #131b2b;
}

QPushButton[class="primaryBtn"] {
    background-color: #c9a24b;
    color: #0f172a;
    border: none;
    border-radius: 6px;
    padding: 8px 16px;
    font-weight: 700;
}
QPushButton[class="primaryBtn"]:hover {
    background-color: #d8b461;
}
QPushButton[class="primaryBtn"]:disabled {
    background-color: #3a465c;
    color: #94a3b8;
}

QPushButton[class="secondaryBtn"] {
    background-color: #162033;
    color: #e5e7eb;
    border: 1px solid #2a3950;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton[class="secondaryBtn"]:hover {
    border-color: #c9a24b;
}
QPushButton[class="secondaryBtn"]:disabled {
    color: #64748b;
    border-color: #1f2937;
}

QPushButton[class="dangerBtn"] {
    background-color: #3f1d24;
    color: #fca5a5;
    border: 1px solid #7f1d1d;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton[class="dangerBtn"]:hover {
    background-color: #5c2630;
}
QPushButton[class="dangerBtn"]:disabled {
    background-color: #1f2937;
    color: #64748b;
    border-color: #334155;
}

QTabWidget::pane {
    border: 1px solid #243247;
    background-color: #111827;
    border-radius: 6px;
    top: -1px;
}
QTabBar::tab {
    background-color: #162033;
    color: #94a3b8;
    border: 1px solid #243247;
    border-bottom: none;
    padding: 8px 16px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #111827;
    color: #c9a24b;
    border-top: 2px solid #c9a24b;
}

QTableWidget {
    background-color: #162033;
    alternate-background-color: #1a263c;
    color: #e5e7eb;
    gridline-color: #243247;
    border: 1px solid #243247;
    border-radius: 6px;
    selection-background-color: #273b5c;
    selection-color: #f8fafc;
}
QHeaderView::section {
    background-color: #0f172a;
    color: #c9a24b;
    border: none;
    border-bottom: 1px solid #243247;
    padding: 7px 8px;
    font-weight: 700;
    font-size: 9pt;
}

QLabel[class="errorBanner"] {
    background-color: #3f1d24;
    color: #fecaca;
    border: 1px solid #7f1d1d;
    border-radius: 6px;
    padding: 8px 10px;
    font-size: 9pt;
}

QLabel[class="infoBanner"] {
    background-color: #17253d;
    color: #dbeafe;
    border: 1px solid #2a3f63;
    border-radius: 6px;
    padding: 8px 10px;
    font-size: 9pt;
}

QCheckBox {
    spacing: 8px;
    background: transparent;
}
"""

LIGHT_QSS = """
QWidget {
    background-color: #f4f6f9;
    color: #1e293b;
    font-family: "Segoe UI", Arial, sans-serif;
    font-size: 10pt;
}

QMainWindow {
    background-color: #eef1f5;
}

#Sidebar {
    background: qlineargradient(x1:0, y1:0, x2:0, y2:1, stop:0 #064e3b, stop:1 #047857);
    border-right: 1px solid #065f46;
}

#BrandTitle {
    color: #ecfdf5;
    font-size: 13pt;
    font-weight: 700;
    background: transparent;
}

#BrandSubtitle {
    color: #6ee7b7;
    font-size: 8.5pt;
    font-weight: 600;
    letter-spacing: 0.5px;
    background: transparent;
}

QPushButton#SidebarToggle {
    background-color: #065f46;
    color: #ecfdf5;
    border: 1px solid #10b981;
    border-radius: 6px;
    padding: 6px;
    font-size: 11pt;
}
QPushButton#SidebarToggle:hover {
    border-color: #a7f3d0;
    color: #ffffff;
}

QPushButton[class="navItem"] {
    background-color: transparent;
    color: #d1fae5;
    border: none;
    border-left: 3px solid transparent;
    border-radius: 6px;
    text-align: left;
    padding: 10px 12px;
    font-size: 10pt;
}
QPushButton[class="navItem"]:hover {
    background-color: rgba(255, 255, 255, 0.12);
    color: #ffffff;
}
QPushButton[class="navItem"]:checked {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 rgba(255, 255, 255, 0.22), stop:1 rgba(16, 185, 129, 0.14));
    color: #ffffff;
    border-left: 3px solid #6ee7b7;
    font-weight: 600;
}

#TopBar {
    background-color: #ffffff;
    border-bottom: 1px solid #d1fae5;
}

#PageTitle {
    color: #064e3b;
    font-size: 15pt;
    font-weight: 600;
    background: transparent;
}

QLineEdit#GlobalSearch {
    background-color: #f8fafc;
    color: #1e293b;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 6px 10px;
}
QLineEdit#GlobalSearch:focus {
    border-color: #9c7a26;
}

#UserBadge {
    background-color: #f1f5f9;
    color: #334155;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 5px 10px;
    font-size: 9pt;
}

QPushButton#ThemeToggle {
    background-color: #ffffff;
    color: #18263d;
    border: 1px solid #9c7a26;
    border-radius: 6px;
    padding: 6px 12px;
    font-size: 9.5pt;
    font-weight: 600;
}
QPushButton#ThemeToggle:hover {
    background-color: #fdf8ec;
}

#ContentArea {
    background-color: #f4f6f9;
}

QFrame[class="card"] {
    background-color: #ffffff;
    border: 1px solid #d8dee8;
    border-radius: 8px;
}

QLabel[class="cardTitle"] {
    color: #8a6a1f;
    font-size: 9pt;
    font-weight: 700;
    letter-spacing: 0.4px;
    background: transparent;
}

QLabel[class="cardValue"] {
    color: #18263d;
    font-size: 14pt;
    font-weight: 600;
    background: transparent;
}

QLabel[class="cardBody"] {
    color: #334155;
    font-size: 9.5pt;
    background: transparent;
}

QLabel[class="muted"] {
    color: #64748b;
    font-size: 9pt;
    background: transparent;
}

QLabel[class="heading"] {
    color: #18263d;
    font-size: 13pt;
    font-weight: 600;
    background: transparent;
}

QLabel[class="pill"] {
    background-color: #f8f1df;
    color: #7c5f18;
    border: 1px solid #e1cfa1;
    border-radius: 4px;
    padding: 2px 8px;
    font-size: 8.5pt;
    font-weight: 600;
}

QStatusBar {
    background-color: #ffffff;
    color: #475569;
    border-top: 1px solid #d8dee8;
    font-size: 8.5pt;
}
QStatusBar QLabel {
    background: transparent;
    color: #475569;
    padding: 0 8px;
}

QDialog {
    background-color: #f4f6f9;
}

QLineEdit, QTextEdit, QComboBox, QSpinBox {
    background-color: #ffffff;
    color: #1e293b;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 6px 10px;
}
QLineEdit:focus, QTextEdit:focus, QComboBox:focus, QSpinBox:focus {
    border-color: #9c7a26;
}
QLineEdit:disabled, QComboBox:disabled, QSpinBox:disabled {
    color: #64748b;
    background-color: #f1f5f9;
}

QPushButton[class="primaryBtn"] {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #047857, stop:1 #059669);
    color: #ffffff;
    border: 1px solid #047857;
    border-radius: 6px;
    padding: 8px 16px;
    font-weight: 700;
}
QPushButton[class="primaryBtn"]:hover {
    background: qlineargradient(x1:0, y1:0, x2:1, y2:0, stop:0 #065f46, stop:1 #047857);
}
QPushButton[class="primaryBtn"]:disabled {
    background-color: #cbd5e1;
    color: #64748b;
    border-color: #cbd5e1;
}

QPushButton[class="secondaryBtn"] {
    background-color: #ffffff;
    color: #18263d;
    border: 1px solid #cbd5e1;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton[class="secondaryBtn"]:hover {
    border-color: #9c7a26;
}
QPushButton[class="secondaryBtn"]:disabled {
    color: #94a3b8;
    border-color: #e2e8f0;
}

QPushButton[class="dangerBtn"] {
    background-color: #fef2f2;
    color: #991b1b;
    border: 1px solid #fecaca;
    border-radius: 6px;
    padding: 7px 14px;
    font-weight: 600;
}
QPushButton[class="dangerBtn"]:hover {
    background-color: #fee2e2;
}
QPushButton[class="dangerBtn"]:disabled {
    background-color: #f1f5f9;
    color: #94a3b8;
    border-color: #e2e8f0;
}

QTabWidget::pane {
    border: 1px solid #d8dee8;
    background-color: #f4f6f9;
    border-radius: 6px;
    top: -1px;
}
QTabBar::tab {
    background-color: #e9edf3;
    color: #475569;
    border: 1px solid #d8dee8;
    border-bottom: none;
    padding: 8px 16px;
    margin-right: 4px;
    border-top-left-radius: 6px;
    border-top-right-radius: 6px;
    font-weight: 600;
}
QTabBar::tab:selected {
    background-color: #ffffff;
    color: #18263d;
    border-top: 2px solid #9c7a26;
}

QTableWidget {
    background-color: #ffffff;
    alternate-background-color: #f8fafc;
    color: #1e293b;
    gridline-color: #e2e8f0;
    border: 1px solid #d8dee8;
    border-radius: 6px;
    selection-background-color: #e6ecf5;
    selection-color: #18263d;
}
QHeaderView::section {
    background-color: #18263d;
    color: #f8fafc;
    border: none;
    border-bottom: 1px solid #18263d;
    padding: 7px 8px;
    font-weight: 700;
    font-size: 9pt;
}

QLabel[class="errorBanner"] {
    background-color: #fef2f2;
    color: #991b1b;
    border: 1px solid #fecaca;
    border-radius: 6px;
    padding: 8px 10px;
    font-size: 9pt;
}

QLabel[class="infoBanner"] {
    background-color: #eff6ff;
    color: #1e3a8a;
    border: 1px solid #bfdbfe;
    border-radius: 6px;
    padding: 8px 10px;
    font-size: 9pt;
}

QCheckBox {
    spacing: 8px;
    background: transparent;
}
"""


def get_stylesheet(theme_mode: str, scale: float = 1.0) -> str:
    """Return the QSS stylesheet for ``dark`` or ``light`` mode, scaled by ``scale``."""
    base = DARK_QSS if theme_mode.lower() == "dark" else LIGHT_QSS
    return _scale_qss(base, scale)


def get_asset_path(filename: str):
    """Resolve an asset path in both source execution and PyInstaller bundles."""
    import sys
    from pathlib import Path

    meipass = getattr(sys, "_MEIPASS", None)
    if meipass:
        candidate = Path(meipass) / "app" / "assets" / filename
        if candidate.exists():
            return candidate
    return Path(__file__).resolve().parent.parent / "assets" / filename


def load_logo_pixmap(size: int = 36):
    """Load the original application logo scaled proportionally without cropping."""
    from PySide6.QtCore import Qt
    from PySide6.QtGui import QPixmap

    pm = QPixmap(str(get_asset_path("logo.png")))
    if pm.isNull():
        return pm
    return pm.scaled(size, size, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
