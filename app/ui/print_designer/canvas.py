"""Millimetre-accurate QGraphicsView canvas, rulers, field items, and Undo/Redo commands.

Coordinate contract:
- Scene units are canonical device-independent pixels at 100% zoom (`BASE_PX_PER_MM`).
- Zooming scales only the QGraphicsView transform; stored `TemplateFieldSpec` coordinates
  remain strictly in floating-point millimetres.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from PySide6.QtCore import QPointF, QRectF, Qt, Signal
from PySide6.QtGui import (
    QBrush,
    QColor,
    QFont,
    QMouseEvent,
    QPainter,
    QPen,
    QPixmap,
    QTextOption,
    QTransform,
    QUndoCommand,
    QUndoStack,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QGraphicsItem,
    QGraphicsRectItem,
    QGraphicsScene,
    QGraphicsView,
    QStyleOptionGraphicsItem,
    QWidget,
)

from app.domain.templates import (
    BASE_PX_PER_MM,
    TemplateFieldSpec,
    mm_to_px,
    parse_crossing_style,
    px_to_mm,
    snap_mm,
)

_HANDLE_SIZE_PX = 7.0
_HANDLE_POSITIONS = ("tl", "t", "tr", "r", "br", "b", "bl", "l")


class MoveResizeFieldCommand(QUndoCommand):
    """Undoable move/resize operation stored in canonical millimetres."""

    def __init__(
        self,
        canvas: "StationeryCanvas",
        field_key: str,
        old_rect: tuple[float, float, float, float],
        new_rect: tuple[float, float, float, float],
        text: str = "Move/Resize Field",
    ) -> None:
        super().__init__(text)
        self.canvas = canvas
        self.field_key = field_key
        self.old_rect = old_rect
        self.new_rect = new_rect

    def redo(self) -> None:
        self.canvas.apply_field_rect(self.field_key, *self.new_rect)

    def undo(self) -> None:
        self.canvas.apply_field_rect(self.field_key, *self.old_rect)


class AddFieldCommand(QUndoCommand):
    def __init__(self, canvas: "StationeryCanvas", spec: TemplateFieldSpec) -> None:
        super().__init__(f"Add {spec.display_label}")
        self.canvas = canvas
        self.spec = spec.clone()

    def redo(self) -> None:
        self.canvas._insert_field_internal(self.spec.clone())

    def undo(self) -> None:
        self.canvas._remove_field_internal(self.spec.field_key)


class DeleteFieldCommand(QUndoCommand):
    def __init__(self, canvas: "StationeryCanvas", spec: TemplateFieldSpec) -> None:
        super().__init__(f"Delete {spec.display_label}")
        self.canvas = canvas
        self.spec = spec.clone()

    def redo(self) -> None:
        self.canvas._remove_field_internal(self.spec.field_key)

    def undo(self) -> None:
        self.canvas._insert_field_internal(self.spec.clone())


class UpdateFieldPropsCommand(QUndoCommand):
    def __init__(
        self,
        canvas: "StationeryCanvas",
        old_spec: TemplateFieldSpec,
        new_spec: TemplateFieldSpec,
        text: str = "Edit Field Properties",
    ) -> None:
        super().__init__(text)
        self.canvas = canvas
        self.old_spec = old_spec.clone()
        self.new_spec = new_spec.clone()

    def redo(self) -> None:
        self.canvas._replace_field_spec_internal(self.new_spec.clone())

    def undo(self) -> None:
        self.canvas._replace_field_spec_internal(self.old_spec.clone())


class FieldGraphicsItem(QGraphicsRectItem):
    """Interactive draggable/resizable bounding box for a single template field."""

    def __init__(
        self,
        spec: TemplateFieldSpec,
        canvas: "StationeryCanvas",
    ) -> None:
        w_px = mm_to_px(spec.width_mm)
        h_px = mm_to_px(spec.height_mm)
        super().__init__(0.0, 0.0, w_px, h_px)
        self.spec = spec
        self.canvas = canvas
        self.has_warning = False
        self._resizing_handle: str | None = None
        self._drag_start_rect_mm: tuple[float, float, float, float] | None = None
        self._resize_start_scene_pos: QPointF | None = None

        self.setPos(mm_to_px(spec.x_mm), mm_to_px(spec.y_mm))
        self.setTransformOriginPoint(w_px / 2.0, h_px / 2.0)
        self.setRotation(float(spec.rotation_deg))
        self.setZValue(10 + spec.z_order)
        self.setFlags(
            QGraphicsItem.GraphicsItemFlag.ItemIsSelectable
            | QGraphicsItem.GraphicsItemFlag.ItemIsMovable
            | QGraphicsItem.GraphicsItemFlag.ItemSendsGeometryChanges
        )
        self.setAcceptHoverEvents(True)

    def sync_from_spec(self) -> None:
        w_px = mm_to_px(self.spec.width_mm)
        h_px = mm_to_px(self.spec.height_mm)
        self.setRect(0.0, 0.0, w_px, h_px)
        self.setTransformOriginPoint(w_px / 2.0, h_px / 2.0)
        self.setRotation(float(self.spec.rotation_deg))
        self.setPos(mm_to_px(self.spec.x_mm), mm_to_px(self.spec.y_mm))
        self.setVisible(self.spec.is_visible)
        self.setZValue(10 + self.spec.z_order)
        self.update()

    def _current_rect_mm(self) -> tuple[float, float, float, float]:
        return (
            round(px_to_mm(self.pos().x()), 2),
            round(px_to_mm(self.pos().y()), 2),
            round(px_to_mm(self.rect().width()), 2),
            round(px_to_mm(self.rect().height()), 2),
        )

    def _handle_rects(self) -> dict[str, QRectF]:
        r = self.rect()
        hs = _HANDLE_SIZE_PX
        half = hs / 2.0
        cx, cy = r.center().x(), r.center().y()
        return {
            "tl": QRectF(r.left() - half, r.top() - half, hs, hs),
            "t": QRectF(cx - half, r.top() - half, hs, hs),
            "tr": QRectF(r.right() - half, r.top() - half, hs, hs),
            "r": QRectF(r.right() - half, cy - half, hs, hs),
            "br": QRectF(r.right() - half, r.bottom() - half, hs, hs),
            "b": QRectF(cx - half, r.bottom() - half, hs, hs),
            "bl": QRectF(r.left() - half, r.bottom() - half, hs, hs),
            "l": QRectF(r.left() - half, cy - half, hs, hs),
        }

    def _hit_handle(self, pos: QPointF) -> str | None:
        if not self.isSelected():
            return None
        for name, hrect in self._handle_rects().items():
            if hrect.adjusted(-3, -3, 3, 3).contains(pos):
                return name
        return None

    def hoverMoveEvent(self, event) -> None:
        if self.canvas.is_read_only:
            self.setCursor(Qt.CursorShape.ArrowCursor)
            super().hoverMoveEvent(event)
            return
        handle = self._hit_handle(event.pos())
        cursor_map = {
            "tl": Qt.CursorShape.SizeFDiagCursor,
            "br": Qt.CursorShape.SizeFDiagCursor,
            "tr": Qt.CursorShape.SizeBDiagCursor,
            "bl": Qt.CursorShape.SizeBDiagCursor,
            "l": Qt.CursorShape.SizeHorCursor,
            "r": Qt.CursorShape.SizeHorCursor,
            "t": Qt.CursorShape.SizeVerCursor,
            "b": Qt.CursorShape.SizeVerCursor,
        }
        self.setCursor(cursor_map.get(handle, Qt.CursorShape.SizeAllCursor))
        super().hoverMoveEvent(event)

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self.canvas.is_read_only:
            self._drag_start_rect_mm = (
                self.spec.x_mm,
                self.spec.y_mm,
                self.spec.width_mm,
                self.spec.height_mm,
            )
            handle = self._hit_handle(event.pos())
            if handle is not None:
                self._resizing_handle = handle
                self._resize_start_scene_pos = event.scenePos()
                event.accept()
                return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._resizing_handle and self._drag_start_rect_mm and self._resize_start_scene_pos:
            ox, oy, ow, oh = self._drag_start_rect_mm
            dx_mm = px_to_mm(event.scenePos().x() - self._resize_start_scene_pos.x())
            dy_mm = px_to_mm(event.scenePos().y() - self._resize_start_scene_pos.y())

            nx, ny, nw, nh = ox, oy, ow, oh
            h = self._resizing_handle
            if "r" in h:
                nw = ow + dx_mm
            if "l" in h:
                nx = ox + dx_mm
                nw = ow - dx_mm
            if "b" in h:
                nh = oh + dy_mm
            if "t" in h:
                ny = oy + dy_mm
                nh = oh - dy_mm

            if self.canvas.snap_to_grid:
                gs = self.canvas.grid_spacing_mm
                if "l" in h:
                    nx = snap_mm(nx, gs)
                if "t" in h:
                    ny = snap_mm(ny, gs)
                if "r" in h:
                    nw = max(2.0, snap_mm(ox + nw, gs) - nx)
                if "b" in h:
                    nh = max(2.0, snap_mm(oy + nh, gs) - ny)

            nw = max(2.0, round(nw, 2))
            nh = max(2.0, round(nh, 2))
            nx = round(nx, 2)
            ny = round(ny, 2)

            self.setPos(mm_to_px(nx), mm_to_px(ny))
            self.setRect(0.0, 0.0, mm_to_px(nw), mm_to_px(nh))
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._resizing_handle and self._drag_start_rect_mm:
            old_rect = self._drag_start_rect_mm
            new_rect = self._current_rect_mm()
            self._resizing_handle = None
            self._resize_start_scene_pos = None
            self._drag_start_rect_mm = None
            if old_rect != new_rect:
                self.canvas.push_move_resize_command(self.spec.field_key, old_rect, new_rect, "Resize Field")
            event.accept()
            return

        super().mouseReleaseEvent(event)
        if self._drag_start_rect_mm and not self.canvas.is_read_only:
            old_rect = self._drag_start_rect_mm
            nx, ny, nw, nh = self._current_rect_mm()
            if self.canvas.snap_to_grid:
                gs = self.canvas.grid_spacing_mm
                nx = snap_mm(nx, gs)
                ny = snap_mm(ny, gs)
            new_rect = (nx, ny, nw, nh)
            self._drag_start_rect_mm = None
            if old_rect != new_rect:
                self.canvas.push_move_resize_command(self.spec.field_key, old_rect, new_rect, "Move Field")
            else:
                self.sync_from_spec()

    def paint(
        self,
        painter: QPainter,
        _option: QStyleOptionGraphicsItem,
        _widget: QWidget | None = None,
    ) -> None:
        r = self.rect()
        selected = self.isSelected()

        # Subtle fill so fields are visible over scans without hiding form lines.
        fill = QColor(201, 162, 75, 42) if selected else QColor(24, 38, 61, 20)
        if self.has_warning:
            fill = QColor(220, 38, 38, 38)
        painter.fillRect(r, fill)

        # Border
        if self.has_warning:
            pen = QPen(QColor("#dc2626"), 1.6, Qt.PenStyle.DashLine)
        elif selected:
            pen = QPen(QColor("#c9a24b"), 1.8, Qt.PenStyle.SolidLine)
        else:
            pen = QPen(QColor("#1e3a8a"), 1.0, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawRect(r)

        # Render preview text using typography settings
        font = QFont(self.spec.font_family)
        font.setPointSizeF(self.spec.font_size_pt)
        font.setBold(self.spec.is_bold)
        font.setItalic(self.spec.is_italic)
        painter.setFont(font)
        painter.setPen(QColor("#111827"))

        h_map = {
            "left": Qt.AlignmentFlag.AlignLeft,
            "center": Qt.AlignmentFlag.AlignHCenter,
            "right": Qt.AlignmentFlag.AlignRight,
        }
        v_map = {
            "top": Qt.AlignmentFlag.AlignTop,
            "center": Qt.AlignmentFlag.AlignVCenter,
            "bottom": Qt.AlignmentFlag.AlignBottom,
        }
        flags = int(
            h_map.get(self.spec.horizontal_alignment, Qt.AlignmentFlag.AlignLeft)
            | v_map.get(self.spec.vertical_alignment, Qt.AlignmentFlag.AlignTop)
        )
        if self.spec.wrap_mode == "word":
            flags |= int(Qt.TextFlag.TextWordWrap)

        text_rect = r.adjusted(2.0, 1.0, -2.0, -1.0)
        if self.spec.field_key == "crossing_mark":
            angle_deg, spacing_mm = parse_crossing_style(self.spec.format_pattern)
            half_gap = mm_to_px(spacing_mm) / 2.0
            line_w = min(r.width(), r.height() * 1.6) * 0.9
            painter.save()
            painter.translate(r.center())
            painter.rotate(angle_deg)
            line_pen = QPen(QColor("#111827"), 1.3)
            line_pen.setCosmetic(True)
            painter.setPen(line_pen)
            painter.drawLine(QPointF(-line_w / 2.0, -half_gap), QPointF(line_w / 2.0, -half_gap))
            painter.drawLine(QPointF(-line_w / 2.0, half_gap), QPointF(line_w / 2.0, half_gap))
            painter.drawText(
                QRectF(-line_w / 2.0, -half_gap, line_w, half_gap * 2.0),
                int(Qt.AlignmentFlag.AlignCenter),
                self.spec.preview_text() or "A/C PAYEE ONLY",
            )
            painter.restore()
        else:
            painter.drawText(text_rect, flags, self.spec.preview_text())

        # Resize handles when selected and editable
        if selected and not self.canvas.is_read_only:
            painter.setBrush(QBrush(QColor("#c9a24b")))
            hp = QPen(QColor("#0f172a"), 1.0)
            hp.setCosmetic(True)
            painter.setPen(hp)
            for hrect in self._handle_rects().values():
                painter.drawRect(hrect)


class RulerWidget(QWidget):
    """Millimetre ruler synchronized to the stationery canvas zoom and scroll offset."""

    RULER_THICKNESS = 26

    def __init__(self, orientation: Qt.Orientation, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.orientation = orientation
        self._origin_px = 0.0
        self._zoom = 1.0
        self._length_mm = 0.0

        if orientation == Qt.Orientation.Horizontal:
            self.setFixedHeight(self.RULER_THICKNESS)
        else:
            self.setFixedWidth(self.RULER_THICKNESS)

    def update_metrics(self, *, origin_px: float, zoom: float, length_mm: float) -> None:
        self._origin_px = origin_px
        self._zoom = max(0.1, zoom)
        self._length_mm = max(0.0, length_mm)
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        bg = QColor("#0f172a")
        fg = QColor("#cbd5e1")
        tick_color = QColor("#64748b")
        accent = QColor("#c9a24b")

        painter.fillRect(self.rect(), bg)
        painter.setPen(tick_color)
        font = QFont("Segoe UI", 7)
        painter.setFont(font)

        px_per_mm = BASE_PX_PER_MM * self._zoom
        if px_per_mm <= 0:
            return

        # Choose readable tick step based on zoom
        major_step = 10
        if px_per_mm < 2.2:
            major_step = 20
        elif px_per_mm > 8.0:
            major_step = 5

        max_mm = int(self._length_mm) + 20
        is_horiz = self.orientation == Qt.Orientation.Horizontal

        for mm in range(0, max_mm + 1):
            pos = self._origin_px + mm * px_per_mm
            if is_horiz and (pos < -20 or pos > self.width() + 20):
                continue
            if not is_horiz and (pos < -20 or pos > self.height() + 20):
                continue

            if mm % major_step == 0:
                tick_len = 11
                painter.setPen(accent if mm == 0 else fg)
                if is_horiz:
                    painter.drawLine(int(pos), self.height() - tick_len, int(pos), self.height())
                    painter.drawText(int(pos) + 2, 11, str(mm))
                else:
                    painter.drawLine(self.width() - tick_len, int(pos), self.width(), int(pos))
                    painter.save()
                    painter.translate(10, int(pos) - 2)
                    painter.rotate(-90)
                    painter.drawText(0, 0, str(mm))
                    painter.restore()
            elif mm % 5 == 0 and px_per_mm >= 1.6:
                painter.setPen(tick_color)
                if is_horiz:
                    painter.drawLine(int(pos), self.height() - 7, int(pos), self.height())
                else:
                    painter.drawLine(self.width() - 7, int(pos), self.width(), int(pos))
            elif px_per_mm >= 3.0:
                painter.setPen(tick_color)
                if is_horiz:
                    painter.drawLine(int(pos), self.height() - 4, int(pos), self.height())
                else:
                    painter.drawLine(self.width() - 4, int(pos), self.width(), int(pos))


class StationeryCanvas(QGraphicsView):
    """Zoomable, pannable physical-scale stationery editing canvas."""

    selection_changed = Signal(object)  # field_key | None
    fields_changed = Signal()
    zoom_changed = Signal(float)
    viewport_updated = Signal()

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._scene = QGraphicsScene(self)
        self.setScene(self._scene)
        self.setRenderHints(
            QPainter.RenderHint.Antialiasing
            | QPainter.RenderHint.TextAntialiasing
            | QPainter.RenderHint.SmoothPixmapTransform
        )
        self.setBackgroundBrush(QColor("#1e293b"))
        self.setTransformationAnchor(QGraphicsView.ViewportAnchor.AnchorUnderMouse)
        self.setDragMode(QGraphicsView.DragMode.NoDrag)

        self.undo_stack = QUndoStack(self)
        self.width_mm = 0.0
        self.height_mm = 0.0
        self.zoom = 1.0
        self.show_grid = True
        self.snap_to_grid = True
        self.grid_spacing_mm = 5.0
        self.show_scan = True
        self.scan_pixmap: QPixmap | None = None
        self.scan_rotation_deg = 0
        self.is_read_only = False
        self._pan_mode = False
        self._is_panning = False
        self._pan_start = None

        self._fields: dict[str, TemplateFieldSpec] = {}
        self._items: dict[str, FieldGraphicsItem] = {}

        self._scene.selectionChanged.connect(self._on_selection_changed)
        self.horizontalScrollBar().valueChanged.connect(lambda _v: self.viewport_updated.emit())
        self.verticalScrollBar().valueChanged.connect(lambda _v: self.viewport_updated.emit())

    def load_document(
        self,
        *,
        width_mm: float,
        height_mm: float,
        fields: list[TemplateFieldSpec],
        scan_path: str | None,
        scan_rotation_deg: int = 0,
        read_only: bool = False,
    ) -> None:
        self.undo_stack.clear()
        self._scene.clear()
        self._fields.clear()
        self._items.clear()

        self.width_mm = float(width_mm)
        self.height_mm = float(height_mm)
        self.is_read_only = read_only
        self.scan_rotation_deg = int(scan_rotation_deg) % 360
        self.set_scan_image(scan_path)

        w_px = mm_to_px(self.width_mm)
        h_px = mm_to_px(self.height_mm)
        self._scene.setSceneRect(-40.0, -40.0, w_px + 80.0, h_px + 80.0)

        for spec in fields:
            cloned = spec.clone()
            self._fields[cloned.field_key] = cloned
            item = FieldGraphicsItem(cloned, self)
            self._items[cloned.field_key] = item
            self._scene.addItem(item)
            if self.is_read_only:
                item.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsMovable, False)

        self.fields_changed.emit()
        self.viewport().update()
        self.viewport_updated.emit()

    def set_scan_image(self, scan_path: str | None) -> None:
        if scan_path and Path(scan_path).is_file():
            pix = QPixmap(scan_path)
            self.scan_pixmap = pix if not pix.isNull() else None
        else:
            self.scan_pixmap = None
        self.viewport().update()

    def set_scan_rotation(self, angle_deg: int) -> None:
        """Rotate ONLY the displayed reference scan (never fields or physical page size)."""
        self.scan_rotation_deg = int(angle_deg) % 360
        self.viewport().update()

    def set_zoom(self, zoom: float) -> None:
        clamped = max(0.25, min(float(zoom), 4.0))
        self.zoom = clamped
        self.setTransform(QTransform.fromScale(self.zoom, self.zoom))
        self.zoom_changed.emit(self.zoom)
        self.viewport_updated.emit()

    def zoom_to_fit(self) -> None:
        if self.width_mm <= 0 or self.height_mm <= 0:
            return
        w_px = mm_to_px(self.width_mm) + 40
        h_px = mm_to_px(self.height_mm) + 40
        vw = max(100, self.viewport().width())
        vh = max(100, self.viewport().height())
        fit = min(vw / w_px, vh / h_px)
        self.set_zoom(fit)
        self.centerOn(mm_to_px(self.width_mm) / 2.0, mm_to_px(self.height_mm) / 2.0)

    def set_pan_mode(self, enabled: bool) -> None:
        self._pan_mode = enabled
        self.setCursor(Qt.CursorShape.OpenHandCursor if enabled else Qt.CursorShape.ArrowCursor)

    def set_warning_keys(self, warning_keys: set[str]) -> None:
        for key, item in self._items.items():
            item.has_warning = key in warning_keys
            item.update()

    def get_fields(self) -> list[TemplateFieldSpec]:
        return [
            self._fields[k].clone()
            for k in sorted(self._fields.keys(), key=lambda key: self._fields[key].z_order)
        ]

    def get_field(self, field_key: str) -> TemplateFieldSpec | None:
        spec = self._fields.get(field_key)
        return spec.clone() if spec else None

    def selected_field_key(self) -> str | None:
        items = self._scene.selectedItems()
        for item in items:
            if isinstance(item, FieldGraphicsItem):
                return item.spec.field_key
        return None

    def select_field(self, field_key: str | None) -> None:
        self._scene.clearSelection()
        if field_key and field_key in self._items:
            self._items[field_key].setSelected(True)

    # Undo/Redo command entry points
    def add_field(self, spec: TemplateFieldSpec) -> None:
        if self.is_read_only:
            return
        self.undo_stack.push(AddFieldCommand(self, spec))

    def delete_field(self, field_key: str) -> None:
        if self.is_read_only or field_key not in self._fields:
            return
        self.undo_stack.push(DeleteFieldCommand(self, self._fields[field_key]))

    def update_field_properties(self, new_spec: TemplateFieldSpec, label: str = "Edit Field") -> None:
        if self.is_read_only or new_spec.field_key not in self._fields:
            return
        old = self._fields[new_spec.field_key]
        self.undo_stack.push(UpdateFieldPropsCommand(self, old, new_spec, label))

    def push_move_resize_command(
        self,
        field_key: str,
        old_rect: tuple[float, float, float, float],
        new_rect: tuple[float, float, float, float],
        text: str = "Move/Resize Field",
    ) -> None:
        self.undo_stack.push(MoveResizeFieldCommand(self, field_key, old_rect, new_rect, text))

    def apply_field_rect(self, field_key: str, x_mm: float, y_mm: float, w_mm: float, h_mm: float) -> None:
        spec = self._fields.get(field_key)
        item = self._items.get(field_key)
        if spec is None or item is None:
            return
        spec.x_mm = round(x_mm, 2)
        spec.y_mm = round(y_mm, 2)
        spec.width_mm = round(w_mm, 2)
        spec.height_mm = round(h_mm, 2)
        item.sync_from_spec()
        self.fields_changed.emit()

    def _insert_field_internal(self, spec: TemplateFieldSpec) -> None:
        self._fields[spec.field_key] = spec
        item = FieldGraphicsItem(spec, self)
        self._items[spec.field_key] = item
        self._scene.addItem(item)
        self.select_field(spec.field_key)
        self.fields_changed.emit()

    def _remove_field_internal(self, field_key: str) -> None:
        item = self._items.pop(field_key, None)
        self._fields.pop(field_key, None)
        if item is not None:
            self._scene.removeItem(item)
        self.fields_changed.emit()

    def _replace_field_spec_internal(self, new_spec: TemplateFieldSpec) -> None:
        key = new_spec.field_key
        if key not in self._fields:
            return
        self._fields[key] = new_spec
        item = self._items[key]
        item.spec = new_spec
        item.sync_from_spec()
        self.fields_changed.emit()

    def _on_selection_changed(self) -> None:
        self.selection_changed.emit(self.selected_field_key())

    def origin_in_viewport(self) -> QPointF:
        return QPointF(self.mapFromScene(QPointF(0.0, 0.0)))

    def drawBackground(self, painter: QPainter, rect: QRectF) -> None:
        super().drawBackground(painter, rect)
        if self.width_mm <= 0 or self.height_mm <= 0:
            return

        page_rect = QRectF(0.0, 0.0, mm_to_px(self.width_mm), mm_to_px(self.height_mm))

        # Drop shadow
        painter.fillRect(page_rect.translated(4.0, 4.0), QColor(0, 0, 0, 90))
        # Physical paper sheet
        painter.fillRect(page_rect, QColor("#ffffff"))

        # Unmodified reference scan background (rotated independently if requested; preserves aspect ratio)
        if self.show_scan and self.scan_pixmap is not None:
            painter.save()
            painter.setOpacity(0.88)
            painter.setClipRect(page_rect)
            rot = self.scan_rotation_deg % 360
            img_w = float(self.scan_pixmap.width())
            img_h = float(self.scan_pixmap.height())
            if img_w > 0 and img_h > 0:
                eff_w, eff_h = (img_h, img_w) if rot in (90, 270) else (img_w, img_h)
                scale = min(page_rect.width() / eff_w, page_rect.height() / eff_h)
                draw_w = img_w * scale
                draw_h = img_h * scale
                painter.translate(page_rect.center())
                if rot:
                    painter.rotate(float(rot))
                painter.drawPixmap(
                    QRectF(-draw_w / 2.0, -draw_h / 2.0, draw_w, draw_h),
                    self.scan_pixmap,
                    QRectF(self.scan_pixmap.rect()),
                )
            painter.restore()

        # Configurable millimetre grid
        if self.show_grid and self.grid_spacing_mm > 0:
            step_px = mm_to_px(self.grid_spacing_mm)
            grid_pen = QPen(QColor(100, 116, 139, 55), 0.7)
            grid_pen.setCosmetic(True)
            painter.setPen(grid_pen)

            x = step_px
            while x < page_rect.right():
                painter.drawLine(QPointF(x, 0.0), QPointF(x, page_rect.bottom()))
                x += step_px

            y = step_px
            while y < page_rect.bottom():
                painter.drawLine(QPointF(0.0, y), QPointF(page_rect.right(), y))
                y += step_px

        border_pen = QPen(QColor("#0f172a"), 1.2)
        border_pen.setCosmetic(True)
        painter.setPen(border_pen)
        painter.drawRect(page_rect)

    def wheelEvent(self, event: QWheelEvent) -> None:
        if event.modifiers() & Qt.KeyboardModifier.ControlModifier:
            delta = event.angleDelta().y()
            factor = 1.15 if delta > 0 else (1.0 / 1.15)
            self.set_zoom(self.zoom * factor)
            event.accept()
            return
        super().wheelEvent(event)

    def mousePressEvent(self, event: QMouseEvent) -> None:
        if event.button() == Qt.MouseButton.MiddleButton or (
            self._pan_mode and event.button() == Qt.MouseButton.LeftButton
        ):
            self._is_panning = True
            self._pan_start = event.pos()
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event: QMouseEvent) -> None:
        if self._is_panning and self._pan_start is not None:
            delta = event.pos() - self._pan_start
            self._pan_start = event.pos()
            self.horizontalScrollBar().setValue(self.horizontalScrollBar().value() - delta.x())
            self.verticalScrollBar().setValue(self.verticalScrollBar().value() - delta.y())
            self.viewport_updated.emit()
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event: QMouseEvent) -> None:
        if self._is_panning:
            self._is_panning = False
            self._pan_start = None
            self.setCursor(Qt.CursorShape.OpenHandCursor if self._pan_mode else Qt.CursorShape.ArrowCursor)
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self.viewport_updated.emit()
