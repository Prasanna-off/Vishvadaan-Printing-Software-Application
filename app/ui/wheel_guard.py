"""Global event filter preventing accidental mouse-wheel value changes.

Requirements:
- Scrolling the mouse wheel over QSpinBox, QDoubleSpinBox, or QComboBox MUST NOT
  change their value or selection accidentally.
- Dropdowns open only when explicitly clicked or activated via keyboard.
- Wheel events are forwarded to the enclosing scroll area so page/panel scrolling
  continues to work smoothly.
"""

from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import (
    QAbstractScrollArea,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QWidget,
)


class WheelGuardEventFilter(QObject):
    """Blocks accidental wheel value changes on spin boxes and combo boxes."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() != QEvent.Type.Wheel:
            return False
        if not isinstance(watched, (QAbstractSpinBox, QComboBox)):
            return False

        # Ignore on the input control so it cannot mutate value/selection.
        event.ignore()

        # Forward to the nearest enclosing QAbstractScrollArea so normal page scrolling works.
        parent = watched.parentWidget()
        while parent is not None:
            if isinstance(parent, QAbstractScrollArea):
                viewport = parent.viewport()
                if viewport is not None:
                    QApplication.sendEvent(viewport, event)
                break
            parent = parent.parentWidget()
        return True


def install_wheel_guard(app: QApplication) -> WheelGuardEventFilter:
    """Install the application-wide mouse-wheel protection filter."""
    filt = WheelGuardEventFilter(app)
    app.installEventFilter(filt)
    return filt


def is_wheel_guarded_widget(widget: QWidget) -> bool:
    return isinstance(widget, (QAbstractSpinBox, QComboBox))
