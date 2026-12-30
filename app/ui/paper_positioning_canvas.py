"""Interactive A4 Landscape (297 x 210 mm) Paper Positioning canvas widget."""

from __future__ import annotations

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import QBrush, QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
)

from app.domain.templates import PrintTemplateSpec
from app.infrastructure.printing.physical_renderer import render_template_to_painter

A4_LANDSCAPE_WIDTH_MM = 297.0
A4_LANDSCAPE_HEIGHT_MM = 210.0
BASE_PX_PER_MM = 96.0 / 25.4
RULER_MARGIN_MM = 10.0

STATIONERY_DIMENSIONS_MM: dict[str, tuple[float, float]] = {
    "donation_receipt": (171.0, 130.0),
    "payment_voucher": (190.0, 126.0),
    "cheque_front": (213.5, 94.0),
    "cheque_reverse": (213.5, 94.0),
}


def get_stationery_dimensions_mm(
    template_type: str,
    template: PrintTemplateSpec | None = None,
) -> tuple[float, float]:
    """Return physical (width_mm, height_mm) for the stationery template type."""
    if template_type in STATIONERY_DIMENSIONS_MM:
        return STATIONERY_DIMENSIONS_MM[template_type]
    if template is not None:
        return float(template.width_mm), float(template.height_mm)
    return (171.0, 130.0)


class DraggableStationeryItem(QGraphicsItem):
    """Draggable stationery sheet containing reference scan and populated fields."""

    def __init__(
        self,
        *,
        width_mm: float,
        height_mm: float,
        template: PrintTemplateSpec | None,
        sample_data: dict[str, str],
        context: dict[str, object],
        show_scan: bool = True,
        on_moved=None,
    ) -> None:
        super().__init__()
        self.width_mm = float(width_mm)
        self.height_mm = float(height_mm)
        self.template = template
        self.sample_data = sample_data
        self.context = context
        self.show_scan = show_scan
        self._on_moved = on_moved
        self._suppress_callback = False

        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges, True)
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable, True)
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        self.setZValue(10.0)

    def max_x_mm(self) -> float:
        return max(0.0, round(A4_LANDSCAPE_WIDTH_MM - self.width_mm, 1))

    def max_y_mm(self) -> float:
        return max(0.0, round(A4_LANDSCAPE_HEIGHT_MM - self.height_mm, 1))

    def set_mm_position(self, x_mm: float, y_mm: float, *, notify: bool = False) -> tuple[float, float]:
        """Move item to clamped (x_mm, y_mm) relative to A4 top-left (0, 0)."""
        clamped_x = round(max(0.0, min(self.max_x_mm(), float(x_mm))), 1)
        clamped_y = round(max(0.0, min(self.max_y_mm(), float(y_mm))), 1)
        self._suppress_callback = not notify
        try:
            self.setPos(
                (RULER_MARGIN_MM + clamped_x) * BASE_PX_PER_MM,
                (RULER_MARGIN_MM + clamped_y) * BASE_PX_PER_MM,
            )
        finally:
            self._suppress_callback = False
        return clamped_x, clamped_y

    def get_mm_position(self) -> tuple[float, float]:
        x_mm = self.pos().x() / BASE_PX_PER_MM - RULER_MARGIN_MM
        y_mm = self.pos().y() / BASE_PX_PER_MM - RULER_MARGIN_MM
        return round(x_mm, 1), round(y_mm, 1)

    def boundingRect(self) -> QRectF:
        return QRectF(
            0.0,
            0.0,
            self.width_mm * BASE_PX_PER_MM,
            self.height_mm * BASE_PX_PER_MM,
        )

    def mousePressEvent(self, event) -> None:
        self.setCursor(Qt.CursorShape.ClosedHandCursor)
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        self.setCursor(Qt.CursorShape.OpenHandCursor)
        super().mouseReleaseEvent(event)

    def itemChange(self, change: QGraphicsItem.GraphicsItemChange, value):
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionChange:
            pt: QPointF = value
            raw_x_mm = pt.x() / BASE_PX_PER_MM - RULER_MARGIN_MM
            raw_y_mm = pt.y() / BASE_PX_PER_MM - RULER_MARGIN_MM
            clamped_x = round(max(0.0, min(self.max_x_mm(), raw_x_mm)), 1)
            clamped_y = round(max(0.0, min(self.max_y_mm(), raw_y_mm)), 1)
            return QPointF(
                (RULER_MARGIN_MM + clamped_x) * BASE_PX_PER_MM,
                (RULER_MARGIN_MM + clamped_y) * BASE_PX_PER_MM,
            )
        if change == QGraphicsItem.GraphicsItemChange.ItemPositionHasChanged:
            if not self._suppress_callback and self._on_moved is not None:
                x_mm, y_mm = self.get_mm_position()
                self._on_moved(x_mm, y_mm)
        return super().itemChange(change, value)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        rect = self.boundingRect()
        painter.save()

        # Stationery sheet background
        painter.fillRect(rect, QColor("#fffdf9"))

        # Render reference scan + populated print fields using the exact physical renderer
        if self.template is not None:
            painter.save()
            painter.setClipRect(rect)
            render_template_to_painter(
                painter,
                self.template,
                self.sample_data,
                offset_x_mm=0.0,
                offset_y_mm=0.0,
                dpi_x=96.0,
                dpi_y=96.0,
                context=self.context,
                include_scan=self.show_scan,
                is_test_print=False,
                use_sample_fallback=True,
                a4_alignment=None,
            )
            painter.restore()

        # Crisp stationery outline
        border_pen = QPen(QColor("#2563eb"), 1.6)
        border_pen.setCosmetic(True)
        painter.setPen(border_pen)
        painter.drawRect(rect)

        # Subtle dimension badge at bottom-right
        badge_font = QFont("Segoe UI", 7)
        badge_font.setBold(True)
        painter.setFont(badge_font)
        painter.setPen(QColor("#1d4ed8"))
        painter.drawText(
            rect.adjusted(4, 2, -6, -4),
            int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignBottom),
            f"{self.width_mm:.1f} × {self.height_mm:.1f} mm",
        )
        painter.restore()


class A4BackgroundItem(QGraphicsRectItem):
    """Renders the A4 Landscape (297 x 210 mm) sheet, mm grid, and top/left rulers."""

    def __init__(self) -> None:
        total_w = (RULER_MARGIN_MM + A4_LANDSCAPE_WIDTH_MM + 4.0) * BASE_PX_PER_MM
        total_h = (RULER_MARGIN_MM + A4_LANDSCAPE_HEIGHT_MM + 4.0) * BASE_PX_PER_MM
        super().__init__(0.0, 0.0, total_w, total_h)
        self.setAcceptedMouseButtons(Qt.MouseButton.NoButton)
        self.setZValue(0.0)

    def paint(self, painter: QPainter, option, widget=None) -> None:
        painter.save()
        ox = RULER_MARGIN_MM * BASE_PX_PER_MM
        oy = RULER_MARGIN_MM * BASE_PX_PER_MM
        a4_w = A4_LANDSCAPE_WIDTH_MM * BASE_PX_PER_MM
        a4_h = A4_LANDSCAPE_HEIGHT_MM * BASE_PX_PER_MM
        a4_rect = QRectF(ox, oy, a4_w, a4_h)

        # Drop shadow + A4 paper sheet
        painter.fillRect(a4_rect.translated(4.0, 4.0), QColor(0, 0, 0, 70))
        painter.fillRect(a4_rect, QColor("#ffffff"))

        # Millimetre grid (5 mm light, 10 mm medium)
        pen_1mm = QPen(QColor("#f1f5f9"), 0.4)
        pen_1mm.setCosmetic(True)
        pen_5mm = QPen(QColor("#e2e8f0"), 0.6)
        pen_5mm.setCosmetic(True)
        pen_10mm = QPen(QColor("#cbd5e1"), 0.9)
        pen_10mm.setCosmetic(True)

        # Draw 1 mm grid only when zoomed in enough, otherwise 5 mm & 10 mm
        lod = option.levelOfDetailFromTransform(painter.worldTransform())
        step = 1 if lod >= 1.4 else 5

        x_mm = step
        while x_mm < A4_LANDSCAPE_WIDTH_MM:
            if x_mm % 10 == 0:
                painter.setPen(pen_10mm)
            elif x_mm % 5 == 0:
                painter.setPen(pen_5mm)
            else:
                painter.setPen(pen_1mm)
            px = ox + x_mm * BASE_PX_PER_MM
            painter.drawLine(QPointF(px, oy), QPointF(px, oy + a4_h))
            x_mm += step

        y_mm = step
        while y_mm < A4_LANDSCAPE_HEIGHT_MM:
            if y_mm % 10 == 0:
                painter.setPen(pen_10mm)
            elif y_mm % 5 == 0:
                painter.setPen(pen_5mm)
            else:
                painter.setPen(pen_1mm)
            py = oy + y_mm * BASE_PX_PER_MM
            painter.drawLine(QPointF(ox, py), QPointF(ox + a4_w, py))
            y_mm += step

        # A4 outline
        a4_pen = QPen(QColor("#475569"), 1.2)
        a4_pen.setCosmetic(True)
        painter.setPen(a4_pen)
        painter.drawRect(a4_rect)

        # Rulers background
        painter.fillRect(QRectF(ox, 0.0, a4_w, oy), QColor("#0f172a"))
        painter.fillRect(QRectF(0.0, oy, ox, a4_h), QColor("#0f172a"))
        painter.fillRect(QRectF(0.0, 0.0, ox, oy), QColor("#1e293b"))

        ruler_pen = QPen(QColor("#94a3b8"), 0.8)
        ruler_pen.setCosmetic(True)
        painter.setPen(ruler_pen)
        ruler_font = QFont("Segoe UI", 6.5)
        painter.setFont(ruler_font)

        # Horizontal ruler (0..297 mm)
        for mm in range(0, int(A4_LANDSCAPE_WIDTH_MM) + 1, 5):
            px = ox + mm * BASE_PX_PER_MM
            tick_h = 5.0 * BASE_PX_PER_MM if mm % 10 == 0 else 2.5 * BASE_PX_PER_MM
            painter.drawLine(QPointF(px, oy), QPointF(px, oy - tick_h))
            if mm % 10 == 0:
                painter.drawText(
                    QRectF(px + 2.0, 1.0, 26.0, oy - tick_h),
                    int(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop),
                    str(mm),
                )

        # Vertical ruler (0..210 mm)
        for mm in range(0, int(A4_LANDSCAPE_HEIGHT_MM) + 1, 5):
            py = oy + mm * BASE_PX_PER_MM
            tick_w = 5.0 * BASE_PX_PER_MM if mm % 10 == 0 else 2.5 * BASE_PX_PER_MM
            painter.drawLine(QPointF(ox, py), QPointF(ox - tick_w, py))
            if mm % 10 == 0:
                painter.drawText(
                    QRectF(1.0, py + 1.0, ox - tick_w - 2.0, 14.0),
                    int(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignTop),
                    str(mm),
                )

        painter.setPen(QColor("#cbd5e1"))
        painter.drawText(
            QRectF(0.0, 0.0, ox, oy),
            int(Qt.AlignmentFlag.AlignCenter),
            "mm",
        )
        painter.restore()


class A4PositioningView(QGraphicsView):
    """Zoomable A4 Landscape positioning canvas with arrow-key nudging."""

    positionChanged = Signal(float, float)
    zoomChanged = Signal(int)

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setBackgroundBrush(QBrush(QColor("#1e293b")))
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)

        self._zoom_pct = 100
        self._bg_item = A4BackgroundItem()
        self._scene.addItem(self._bg_item)
        self._scene.setSceneRect(self._bg_item.rect())
        self._stationery_item: DraggableStationeryItem | None = None

    def set_stationery(
        self,
        *,
        width_mm: float,
        height_mm: float,
        template: PrintTemplateSpec | None,
        sample_data: dict[str, str],
        context: dict[str, object],
        show_scan: bool = True,
        x_mm: float = 0.0,
        y_mm: float = 0.0,
    ) -> tuple[float, float]:
        if self._stationery_item is not None:
            self._scene.removeItem(self._stationery_item)
            self._stationery_item = None

        item = DraggableStationeryItem(
            width_mm=width_mm,
            height_mm=height_mm,
            template=template,
            sample_data=sample_data,
            context=context,
            show_scan=show_scan,
            on_moved=self._handle_item_moved,
        )
        self._scene.addItem(item)
        self._stationery_item = item
        return item.set_mm_position(x_mm, y_mm, notify=False)

    def set_stationery_position(self, x_mm: float, y_mm: float) -> tuple[float, float]:
        if self._stationery_item is None:
            return 0.0, 0.0
        return self._stationery_item.set_mm_position(x_mm, y_mm, notify=False)

    def set_show_scan(self, show_scan: bool) -> None:
        if self._stationery_item is not None:
            self._stationery_item.show_scan = bool(show_scan)
            self._stationery_item.update()

    def nudge(self, dx_mm: float, dy_mm: float) -> None:
        if self._stationery_item is None:
            return
        cur_x, cur_y = self._stationery_item.get_mm_position()
        nx, ny = self._stationery_item.set_mm_position(cur_x + dx_mm, cur_y + dy_mm, notify=False)
        self.positionChanged.emit(nx, ny)

    def _handle_item_moved(self, x_mm: float, y_mm: float) -> None:
        self.positionChanged.emit(x_mm, y_mm)

    def set_zoom_percent(self, pct: int) -> None:
        pct = max(25, min(400, int(pct)))
        self._zoom_pct = pct
        scale = pct / 100.0
        self.resetTransform()
        self.scale(scale, scale)
        self.zoomChanged.emit(pct)

    def fit_window(self) -> None:
        self.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        scale = self.transform().m11()
        self._zoom_pct = max(25, min(400, int(round(scale * 100.0))))
        self.zoomChanged.emit(self._zoom_pct)

    def wheelEvent(self, event) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = 10 if event.angleDelta().y() > 0 else -10
            self.set_zoom_percent(self._zoom_pct + delta)
            event.accept()
            return
        super().wheelEvent(event)

    def keyPressEvent(self, event) -> None:
        step = 1.0 if (event.modifiers() & Qt.KeyboardModifier.ShiftModifier) else 0.1
        key = event.key()
        if key == Qt.Key.Key_Left:
            self.nudge(-step, 0.0)
            event.accept()
            return
        if key == Qt.Key.Key_Right:
            self.nudge(step, 0.0)
            event.accept()
            return
        if key == Qt.Key.Key_Up:
            self.nudge(0.0, -step)
            event.accept()
            return
        if key == Qt.Key.Key_Down:
            self.nudge(0.0, step)
            event.accept()
            return
        super().keyPressEvent(event)
