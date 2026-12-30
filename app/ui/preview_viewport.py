"""Reusable zoomable, auto-fitting preview viewport for Donation, Voucher & Cheque dialogs."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtGui import QPixmap
from PySide6.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QPushButton,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)


class PreviewViewport(QWidget):
    """Centered, scrollable preview viewport with Fit Window, Fit Width, 100%, and Zoom +/-."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._raw_pixmap: QPixmap | None = None
        self._mode: str = "fit_window"  # 'fit_window' | 'fit_width' | 'manual'
        self._zoom: float = 1.0

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(6)

        bar = QHBoxLayout()
        bar.setSpacing(6)

        self.fit_win_btn = QPushButton("Fit Window")
        self.fit_win_btn.setProperty("class", "secondaryBtn")
        self.fit_win_btn.clicked.connect(self.fit_window)

        self.fit_width_btn = QPushButton("Fit Width")
        self.fit_width_btn.setProperty("class", "secondaryBtn")
        self.fit_width_btn.clicked.connect(self.fit_width)

        self.zoom_100_btn = QPushButton("100%")
        self.zoom_100_btn.setProperty("class", "secondaryBtn")
        self.zoom_100_btn.clicked.connect(lambda: self.set_zoom(1.0))

        self.zoom_out_btn = QPushButton("-")
        self.zoom_out_btn.setFixedWidth(30)
        self.zoom_out_btn.setProperty("class", "secondaryBtn")
        self.zoom_out_btn.clicked.connect(lambda: self.set_zoom(self._zoom - 0.15))

        self.zoom_in_btn = QPushButton("+")
        self.zoom_in_btn.setFixedWidth(30)
        self.zoom_in_btn.setProperty("class", "secondaryBtn")
        self.zoom_in_btn.clicked.connect(lambda: self.set_zoom(self._zoom + 0.15))

        self.zoom_label = QLabel("Fit")
        self.zoom_label.setProperty("class", "muted")

        bar.addWidget(self.fit_win_btn)
        bar.addWidget(self.fit_width_btn)
        bar.addWidget(self.zoom_100_btn)
        bar.addWidget(self.zoom_out_btn)
        bar.addWidget(self.zoom_in_btn)
        bar.addWidget(self.zoom_label)
        bar.addStretch()
        root.addLayout(bar)

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label = QLabel()
        self.image_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.image_label.setStyleSheet("background: #1e293b; padding: 8px;")
        self.scroll.setWidget(self.image_label)
        root.addWidget(self.scroll, 1)

    def set_message(self, text: str) -> None:
        self._raw_pixmap = None
        self.image_label.setPixmap(QPixmap())
        self.image_label.setText(text)

    def set_pixmap(self, pm: QPixmap) -> None:
        self._raw_pixmap = pm
        self.image_label.setText("")
        self._apply_scale()

    def fit_window(self) -> None:
        self._mode = "fit_window"
        self._apply_scale()

    def fit_width(self) -> None:
        self._mode = "fit_width"
        self._apply_scale()

    def set_zoom(self, zoom: float) -> None:
        self._mode = "manual"
        self._zoom = max(0.2, min(3.0, float(zoom)))
        self._apply_scale()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if self._mode in ("fit_window", "fit_width"):
            self._apply_scale()

    def _apply_scale(self) -> None:
        if self._raw_pixmap is None or self._raw_pixmap.isNull():
            return
        vp = self.scroll.viewport().size()
        avail_w = max(120, vp.width() - 24)
        avail_h = max(120, vp.height() - 24)
        pw = max(1, self._raw_pixmap.width())
        ph = max(1, self._raw_pixmap.height())

        if self._mode == "fit_window":
            self._zoom = min(avail_w / pw, avail_h / ph)
        elif self._mode == "fit_width":
            self._zoom = avail_w / pw

        target_w = max(40, int(round(pw * self._zoom)))
        target_h = max(40, int(round(ph * self._zoom)))
        scaled = self._raw_pixmap.scaled(
            target_w,
            target_h,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation,
        )
        self.image_label.setPixmap(scaled)
        self.zoom_label.setText(f"{int(round(self._zoom * 100))}%")
