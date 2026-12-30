"""Physical-size millimetre rendering engine using Qt Print Support & QPainter.

Guarantees:
- Origin (0, 0) is top-left of physical stationery; X increases right, Y increases down.
- Converts mm to device dots using actual printer DPI (`mm * dpi / 25.4`), or PDF points (`72 / 25.4`).
- Never silently scales to A4/Letter or applies fit-to-page.
- Respects field rotation (0°, 90°, 180°, 270°) around each field's center.
- Excludes reference scan background during production printing.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QMarginsF, QPointF, QRectF, QSizeF, Qt
from PySide6.QtGui import QColor, QFont, QFontMetricsF, QPainter, QPageLayout, QPageSize, QPen, QPixmap
from PySide6.QtPrintSupport import QPrinter, QPrinterInfo

from app.domain.templates import (
    CATEGORY_DEFAULT_HEADINGS,
    PrintTemplateSpec,
    TemplateFieldSpec,
    mm_to_device_units,
    mm_to_points,
    parse_crossing_style,
)


@dataclass(frozen=True)
class A4AlignmentSpec:
    """A4 paper alignment configuration for feeding smaller stationery in an A4 tray."""

    paper_mode: str = "stationery"  # 'stationery' | 'a4'
    h_align: str = "left"  # 'left' | 'centre' | 'right'
    v_align: str = "top"  # 'top' | 'centre' | 'bottom'
    margin_left_mm: float = 0.0
    margin_right_mm: float = 0.0
    margin_top_mm: float = 0.0
    margin_bottom_mm: float = 0.0
    orientation: str = "portrait"  # 'portrait' | 'landscape'
    rotation_deg: int = 0  # 0 | 90 | 180 | 270


def compute_a4_stationery_origin_mm(
    *,
    stationery_width_mm: float,
    stationery_height_mm: float,
    alignment: A4AlignmentSpec,
) -> tuple[float, float, float, float]:
    """Return (origin_x_mm, origin_y_mm, a4_width_mm, a4_height_mm) without scaling stationery."""
    is_land = alignment.orientation.lower() == "landscape"
    if alignment.paper_mode.lower() == "letter":
        a4_w = 279.4 if is_land else 215.9
        a4_h = 215.9 if is_land else 279.4
    else:
        a4_w = 297.0 if is_land else 210.0
        a4_h = 210.0 if is_land else 297.0

    rot = int(alignment.rotation_deg) % 360
    eff_w, eff_h = (stationery_height_mm, stationery_width_mm) if rot in (90, 270) else (stationery_width_mm, stationery_height_mm)

    avail_w = max(0.0, a4_w - alignment.margin_left_mm - alignment.margin_right_mm)
    avail_h = max(0.0, a4_h - alignment.margin_top_mm - alignment.margin_bottom_mm)

    h = alignment.h_align.lower()
    if h in ("center", "centre"):
        ox = alignment.margin_left_mm + (avail_w - eff_w) / 2.0
    elif h == "right":
        ox = a4_w - alignment.margin_right_mm - eff_w
    else:
        ox = alignment.margin_left_mm

    v = alignment.v_align.lower()
    if v in ("center", "centre", "middle"):
        oy = alignment.margin_top_mm + (avail_h - eff_h) / 2.0
    elif v == "bottom":
        oy = a4_h - alignment.margin_bottom_mm - eff_h
    else:
        oy = alignment.margin_top_mm

    return round(ox, 2), round(oy, 2), a4_w, a4_h


@dataclass(frozen=True)
class PrinterSetupResult:
    configured: bool
    custom_size_supported: bool
    reported_width_mm: float
    reported_height_mm: float
    dpi_x: float
    dpi_y: float
    printable_rect_mm: tuple[float, float, float, float]  # x, y, w, h
    warnings: tuple[str, ...]


def configure_printer_for_stationery(
    printer: QPrinter,
    *,
    width_mm: float,
    height_mm: float,
    orientation: str = "landscape",
    printer_name: str | None = None,
) -> PrinterSetupResult:
    """Configure a ``QPrinter`` with exact custom mm dimensions (no A4 fallback)."""
    warnings: list[str] = []
    if printer_name:
        printer.setPrinterName(printer_name)

    printer.setFullPage(True)
    custom_size = QPageSize(QSizeF(float(width_mm), float(height_mm)), QPageSize.Unit.Millimeter)
    qt_orient = (
        QPageLayout.Orientation.Landscape
        if orientation.lower() == "landscape"
        else QPageLayout.Orientation.Portrait
    )
    layout = QPageLayout(custom_size, qt_orient, QMarginsF(0, 0, 0, 0), QPageLayout.Unit.Millimeter)
    applied = printer.setPageLayout(layout)

    # Read back actual driver-reported page dimensions to detect silent A4/Letter substitution.
    actual_layout = printer.pageLayout()
    actual_full = actual_layout.fullRect(QPageLayout.Unit.Millimeter)
    actual_paint = actual_layout.paintRect(QPageLayout.Unit.Millimeter)
    rep_w = float(actual_full.width())
    rep_h = float(actual_full.height())

    # Allow tolerance for landscape/portrait axis reporting by Qt drivers.
    dims_match = (
        (abs(rep_w - width_mm) <= 2.0 and abs(rep_h - height_mm) <= 2.0)
        or (abs(rep_w - height_mm) <= 2.0 and abs(rep_h - width_mm) <= 2.0)
    )
    if not applied or not dims_match:
        warnings.append(
            f"Printer/driver reported {rep_w:.1f} × {rep_h:.1f} mm instead of requested "
            f"{width_mm:.1f} × {height_mm:.1f} mm. Verify custom paper size support and "
            "disable driver fit-to-page scaling."
        )

    dpi_x = float(printer.physicalDpiX() or printer.logicalDpiX() or 300.0)
    dpi_y = float(printer.physicalDpiY() or printer.logicalDpiY() or 300.0)

    return PrinterSetupResult(
        configured=bool(applied),
        custom_size_supported=dims_match,
        reported_width_mm=rep_w,
        reported_height_mm=rep_h,
        dpi_x=dpi_x,
        dpi_y=dpi_y,
        printable_rect_mm=(
            float(actual_paint.x()),
            float(actual_paint.y()),
            float(actual_paint.width()),
            float(actual_paint.height()),
        ),
        warnings=tuple(warnings),
    )


def validate_effective_printer_settings(
    printer: QPrinter,
    *,
    stationery_x_mm: float = 0.0,
    stationery_y_mm: float = 0.0,
    stationery_w_mm: float = 0.0,
    stationery_h_mm: float = 0.0,
) -> PrinterSetupResult:
    """Validate effective printer page size, orientation, DPI, and hardware margins."""
    warnings: list[str] = []
    layout = printer.pageLayout()
    full_rect = layout.fullRect(QPageLayout.Unit.Millimeter)
    paint_rect = layout.paintRect(QPageLayout.Unit.Millimeter)

    rep_w = float(full_rect.width())
    rep_h = float(full_rect.height())
    is_a4_landscape = (abs(rep_w - 297.0) <= 3.0 and abs(rep_h - 210.0) <= 3.0)
    if not is_a4_landscape:
        warnings.append(
            f"Printer is using {rep_w:.1f} × {rep_h:.1f} mm instead of A4 Landscape (297.0 × 210.0 mm). "
            "Set Paper Size to A4 and Orientation to Landscape in Windows printing preferences."
        )

    left_m = max(0.0, float(paint_rect.x()))
    top_m = max(0.0, float(paint_rect.y()))
    right_m = max(0.0, rep_w - (left_m + float(paint_rect.width())))
    bottom_m = max(0.0, rep_h - (top_m + float(paint_rect.height())))

    if any(m > 0.5 for m in (left_m, top_m, right_m, bottom_m)):
        overlap_notes: list[str] = []
        if stationery_w_mm > 0.0 and stationery_h_mm > 0.0:
            if stationery_x_mm < left_m - 0.1:
                overlap_notes.append(f"left edge ({stationery_x_mm:.1f} mm < {left_m:.1f} mm)")
            if stationery_y_mm < top_m - 0.1:
                overlap_notes.append(f"top edge ({stationery_y_mm:.1f} mm < {top_m:.1f} mm)")
            if stationery_x_mm + stationery_w_mm > rep_w - right_m + 0.1:
                overlap_notes.append("right edge")
            if stationery_y_mm + stationery_h_mm > rep_h - bottom_m + 0.1:
                overlap_notes.append("bottom edge")
        margin_msg = (
            f"Printer hardware margins detected (L:{left_m:.1f}, T:{top_m:.1f}, "
            f"R:{right_m:.1f}, B:{bottom_m:.1f} mm)."
        )
        if overlap_notes:
            margin_msg += (
                f" Stationery overlaps unprintable margin at: {', '.join(overlap_notes)}. "
                "Adjust X/Y in Paper Positioning if content near edges is clipped."
            )
        warnings.append(margin_msg)

    dpi_x = float(printer.physicalDpiX() or printer.logicalDpiX() or 300.0)
    dpi_y = float(printer.physicalDpiY() or printer.logicalDpiY() or 300.0)

    return PrinterSetupResult(
        configured=True,
        custom_size_supported=is_a4_landscape,
        reported_width_mm=rep_w,
        reported_height_mm=rep_h,
        dpi_x=dpi_x,
        dpi_y=dpi_y,
        printable_rect_mm=(
            left_m,
            top_m,
            float(paint_rect.width()),
            float(paint_rect.height()),
        ),
        warnings=tuple(warnings),
    )


def configure_printer_for_a4_landscape(
    printer: QPrinter,
    *,
    printer_name: str | None = None,
    stationery_x_mm: float = 0.0,
    stationery_y_mm: float = 0.0,
    stationery_w_mm: float = 0.0,
    stationery_h_mm: float = 0.0,
) -> PrinterSetupResult:
    """Always request A4 Landscape (297 x 210 mm) with zero software margins and no scaling."""
    if printer_name:
        printer.setPrinterName(printer_name)
    printer.setFullPage(True)
    a4_size = QPageSize(QPageSize.PageSizeId.A4)
    layout = QPageLayout(
        a4_size,
        QPageLayout.Orientation.Landscape,
        QMarginsF(0, 0, 0, 0),
        QPageLayout.Unit.Millimeter,
    )
    applied = printer.setPageLayout(layout)
    res = validate_effective_printer_settings(
        printer,
        stationery_x_mm=stationery_x_mm,
        stationery_y_mm=stationery_y_mm,
        stationery_w_mm=stationery_w_mm,
        stationery_h_mm=stationery_h_mm,
    )
    return PrinterSetupResult(
        configured=bool(applied),
        custom_size_supported=res.custom_size_supported,
        reported_width_mm=res.reported_width_mm,
        reported_height_mm=res.reported_height_mm,
        dpi_x=res.dpi_x,
        dpi_y=res.dpi_y,
        printable_rect_mm=res.printable_rect_mm,
        warnings=res.warnings,
    )


def get_available_windows_printers() -> list[str]:
    """Return installed local/Windows printer names without hardcoding any names."""
    try:
        return sorted(str(name) for name in QPrinterInfo.availablePrinterNames())
    except Exception:
        return []


def test_printer_connection(printer_name: str) -> tuple[bool, str]:
    """Check whether the given printer exists and is reachable in Qt Print Support."""
    if not printer_name:
        return False, "No Windows printer name configured."
    info = QPrinterInfo.printerInfo(printer_name)
    if info.isNull():
        return False, f"Printer '{printer_name}' was not found on this PC."
    state = info.state()
    state_name = str(state).split(".")[-1]
    return True, f"Printer '{printer_name}' found (state: {state_name})."


def resolve_field_value(
    field: TemplateFieldSpec,
    data: dict[str, str],
    context: dict[str, object],
    *,
    use_sample_fallback: bool = True,
) -> str:
    """Resolve the rendered text value for a field given transaction data & document category.

    When ``use_sample_fallback=False`` (real donation/document preview & production print),
    missing optional fields render as blank ``""`` — NEVER as designer sample text or
    internal field keys.
    """
    if field.field_type == "static_text":
        return field.sample_text or field.display_label

    if field.field_key == "voucher_heading" and field.field_key not in data:
        cat = str(context.get("document_category", "")).upper()
        if cat in CATEGORY_DEFAULT_HEADINGS:
            return CATEGORY_DEFAULT_HEADINGS[cat]

    if field.field_key in data:
        return str(data[field.field_key])

    return field.preview_text() if use_sample_fallback else ""


def _draw_rotated_field(
    painter: QPainter,
    *,
    field: TemplateFieldSpec,
    text: str,
    x_mm: float,
    y_mm: float,
    dpi_x: float,
    dpi_y: float,
    draw_debug_box: bool = False,
) -> None:
    x_px = mm_to_device_units(x_mm, dpi_x)
    y_px = mm_to_device_units(y_mm, dpi_y)
    w_px = mm_to_device_units(field.width_mm, dpi_x)
    h_px = mm_to_device_units(field.height_mm, dpi_y)

    cx = x_px + w_px / 2.0
    cy = y_px + h_px / 2.0

    painter.save()
    painter.translate(cx, cy)
    if field.rotation_deg:
        painter.rotate(float(field.rotation_deg))

    local_rect = QRectF(-w_px / 2.0, -h_px / 2.0, w_px, h_px)

    if draw_debug_box:
        pen = QPen(QColor("#94a3b8"), 0.8, Qt.PenStyle.DashLine)
        pen.setCosmetic(True)
        painter.setPen(pen)
        painter.drawRect(local_rect)

    font = QFont(field.font_family)
    font.setPointSizeF(field.font_size_pt)
    font.setBold(field.is_bold)
    font.setItalic(field.is_italic)
    painter.setFont(font)
    painter.setPen(QColor("#000000"))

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
        h_map.get(field.horizontal_alignment, Qt.AlignmentFlag.AlignLeft)
        | v_map.get(field.vertical_alignment, Qt.AlignmentFlag.AlignTop)
    )
    if field.wrap_mode == "word":
        flags |= int(Qt.TextFlag.TextWordWrap)

    if field.field_key == "crossing_mark":
        if not text:
            painter.restore()
            return
        angle_deg, spacing_mm = parse_crossing_style(field.format_pattern)
        fm = QFontMetricsF(font)
        text_w = fm.horizontalAdvance(text)
        text_h = fm.height()
        half_gap = max(mm_to_device_units(spacing_mm, dpi_y) / 2.0, text_h * 0.65)
        line_w = max(w_px * 0.92, text_w + mm_to_device_units(4.0, dpi_x))
        painter.rotate(angle_deg)
        line_pen = QPen(QColor("#000000"), max(1.0, mm_to_device_units(0.35, dpi_y)))
        line_pen.setCosmetic(True)
        painter.setPen(line_pen)
        painter.drawLine(QPointF(-line_w / 2.0, -half_gap), QPointF(line_w / 2.0, -half_gap))
        painter.drawLine(QPointF(-line_w / 2.0, half_gap), QPointF(line_w / 2.0, half_gap))
        painter.drawText(
            QRectF(-line_w / 2.0, -half_gap, line_w, half_gap * 2.0),
            int(Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextDontClip),
            text,
        )
        painter.restore()
        return

    painter.drawText(local_rect, flags, text)
    painter.restore()


def render_template_to_painter(
    painter: QPainter,
    template: PrintTemplateSpec,
    data: dict[str, str],
    *,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
    dpi_x: float = 300.0,
    dpi_y: float = 300.0,
    context: dict[str, object] | None = None,
    include_scan: bool = False,
    is_test_print: bool = False,
    use_sample_fallback: bool = True,
    a4_alignment: A4AlignmentSpec | None = None,
) -> list[str]:
    """Render a template at exact physical mm scale onto ``painter``.

    Never draws the reference scan unless ``include_scan=True`` (explicit preview/test only).
    Returns a list of warnings (e.g., fields shifted outside page bounds by offsets).
    """
    ctx = context or {}
    warnings: list[str] = []

    if a4_alignment is not None and a4_alignment.paper_mode.lower() in ("a4", "letter"):
        ox_mm, oy_mm, _, _ = compute_a4_stationery_origin_mm(
            stationery_width_mm=template.width_mm,
            stationery_height_mm=template.height_mm,
            alignment=a4_alignment,
        )
        painter.save()
        painter.translate(mm_to_device_units(ox_mm, dpi_x), mm_to_device_units(oy_mm, dpi_y))
        rot = int(a4_alignment.rotation_deg) % 360
        if rot == 90:
            painter.translate(mm_to_device_units(template.height_mm, dpi_x), 0.0)
            painter.rotate(90.0)
        elif rot == 180:
            painter.translate(mm_to_device_units(template.width_mm, dpi_x), mm_to_device_units(template.height_mm, dpi_y))
            painter.rotate(180.0)
        elif rot == 270:
            painter.translate(0.0, mm_to_device_units(template.width_mm, dpi_y))
            painter.rotate(270.0)

    page_w = mm_to_device_units(template.width_mm, dpi_x)
    page_h = mm_to_device_units(template.height_mm, dpi_y)

    if include_scan and template.reference_image_path and Path(template.reference_image_path).is_file():
        pix = QPixmap(template.reference_image_path)
        if not pix.isNull():
            painter.save()
            painter.setOpacity(0.55)
            page_rect = QRectF(0, 0, page_w, page_h)
            painter.setClipRect(page_rect)
            rot = int(getattr(template, "scan_rotation_deg", 0) or 0) % 360
            img_w, img_h = float(pix.width()), float(pix.height())
            if img_w > 0 and img_h > 0:
                eff_w, eff_h = (img_h, img_w) if rot in (90, 270) else (img_w, img_h)
                scale = min(page_w / eff_w, page_h / eff_h)
                draw_w, draw_h = img_w * scale, img_h * scale
                painter.translate(page_rect.center())
                if rot:
                    painter.rotate(float(rot))
                painter.drawPixmap(
                    QRectF(-draw_w / 2.0, -draw_h / 2.0, draw_w, draw_h),
                    pix,
                    QRectF(pix.rect()),
                )
            painter.restore()

    if is_test_print:
        painter.save()
        border_pen = QPen(QColor("#1e293b"), 1.0, Qt.PenStyle.DashLine)
        border_pen.setCosmetic(True)
        painter.setPen(border_pen)
        painter.drawRect(QRectF(0, 0, page_w, page_h))

        wm_font = QFont("Segoe UI", 11)
        wm_font.setBold(True)
        painter.setFont(wm_font)
        painter.setPen(QColor("#dc2626"))
        painter.drawText(
            QRectF(mm_to_device_units(3, dpi_x), mm_to_device_units(2, dpi_y), page_w, mm_to_device_units(8, dpi_y)),
            Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignTop,
            f"TEST PRINT — {template.type_display} v{template.version_number} "
            f"(Offset: X {offset_x_mm:+.2f} mm, Y {offset_y_mm:+.2f} mm) — NOT A FINANCIAL DOCUMENT",
        )
        painter.restore()

    for f in sorted(template.fields, key=lambda item: item.z_order):
        if not f.is_visible_for_context(ctx):
            continue
        final_x = f.x_mm + offset_x_mm
        final_y = f.y_mm + offset_y_mm
        if (
            final_x < -0.1
            or final_y < -0.1
            or final_x + f.width_mm > template.width_mm + 0.1
            or final_y + f.height_mm > template.height_mm + 0.1
        ):
            warnings.append(
                f"Field '{f.display_label}' with offset ({offset_x_mm:+.2f}, {offset_y_mm:+.2f} mm) "
                "extends outside page bounds."
            )

        value = resolve_field_value(
            f,
            data,
            ctx,
            use_sample_fallback=use_sample_fallback,
        )
        _draw_rotated_field(
            painter,
            field=f,
            text=value,
            x_mm=final_x,
            y_mm=final_y,
            dpi_x=dpi_x,
            dpi_y=dpi_y,
            draw_debug_box=is_test_print,
        )

    if a4_alignment is not None and a4_alignment.paper_mode.lower() in ("a4", "letter"):
        painter.restore()

    return warnings


def render_calibration_sheet_to_painter(
    painter: QPainter,
    *,
    width_mm: float,
    height_mm: float,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
    dpi_x: float = 300.0,
    dpi_y: float = 300.0,
    printer_label: str = "",
    template_label: str = "",
) -> None:
    """Render a physical-scale calibration test sheet with 10mm square, rulers & rotation checks."""

    def px(mm: float) -> float:
        return mm_to_device_units(mm, dpi_x)

    def py(mm: float) -> float:
        return mm_to_device_units(mm, dpi_y)

    ox, oy = offset_x_mm, offset_y_mm
    pw, ph = px(width_mm), py(height_mm)

    # Outer page boundary
    painter.save()
    pen_outer = QPen(QColor("#000000"), 1.6)
    pen_outer.setCosmetic(True)
    painter.setPen(pen_outer)
    painter.drawRect(QRectF(px(ox), py(oy), pw, ph))

    # 5 mm light grid & 10 mm stronger grid
    grid_5 = QPen(QColor("#cbd5e1"), 0.5)
    grid_5.setCosmetic(True)
    grid_10 = QPen(QColor("#94a3b8"), 0.8)
    grid_10.setCosmetic(True)

    mm = 5
    while mm < width_mm:
        painter.setPen(grid_10 if mm % 10 == 0 else grid_5)
        painter.drawLine(QPointF(px(ox + mm), py(oy)), QPointF(px(ox + mm), py(oy + height_mm)))
        mm += 5

    mm = 5
    while mm < height_mm:
        painter.setPen(grid_10 if mm % 10 == 0 else grid_5)
        painter.drawLine(QPointF(px(ox), py(oy + mm)), QPointF(px(ox + width_mm), py(oy + mm)))
        mm += 5

    # Rulers along top and left edges
    painter.setPen(QColor("#000000"))
    ruler_font = QFont("Segoe UI", 6.5)
    painter.setFont(ruler_font)
    for x in range(0, int(width_mm) + 1, 10):
        painter.drawLine(QPointF(px(ox + x), py(oy)), QPointF(px(ox + x), py(oy + 3.5)))
        painter.drawText(QPointF(px(ox + x + 0.6), py(oy + 6.0)), str(x))
    for y in range(10, int(height_mm) + 1, 10):
        painter.drawLine(QPointF(px(ox), py(oy + y)), QPointF(px(ox + 3.5), py(oy + y)))
        painter.drawText(QPointF(px(ox + 4.2), py(oy + y + 1.5)), str(y))

    # Origin crosshair near (10, 10) + exact (0,0) corner arrow
    cross_pen = QPen(QColor("#dc2626"), 1.2)
    cross_pen.setCosmetic(True)
    painter.setPen(cross_pen)
    painter.drawLine(QPointF(px(ox + 0), py(oy + 0)), QPointF(px(ox + 8), py(oy + 0)))
    painter.drawLine(QPointF(px(ox + 0), py(oy + 0)), QPointF(px(ox + 0), py(oy + 8)))
    painter.drawText(QPointF(px(ox + 9), py(oy + 9)), "ORIGIN (0,0)")

    # Center alignment crosshair marks
    cx_mm, cy_mm = width_mm / 2.0, height_mm / 2.0
    painter.drawLine(QPointF(px(ox + cx_mm - 5), py(oy + cy_mm)), QPointF(px(ox + cx_mm + 5), py(oy + cy_mm)))
    painter.drawLine(QPointF(px(ox + cx_mm), py(oy + cy_mm - 5)), QPointF(px(ox + cx_mm), py(oy + cy_mm + 5)))

    # 10 mm reference square for scale verification
    sq_x, sq_y = 15.0, 20.0
    sq_pen = QPen(QColor("#000000"), 1.4)
    sq_pen.setCosmetic(True)
    painter.setPen(sq_pen)
    painter.drawRect(QRectF(px(ox + sq_x), py(oy + sq_y), px(10.0), py(10.0)))
    painter.setFont(QFont("Segoe UI", 7))
    painter.drawText(QPointF(px(ox + sq_x + 12.0), py(oy + sq_y + 6.0)), "10 mm × 10 mm Scale Check Square")

    # Header warning & metadata
    title_font = QFont("Segoe UI", 9)
    title_font.setBold(True)
    painter.setFont(title_font)
    painter.drawText(
        QPointF(px(ox + 15.0), py(oy + 14.0)),
        "CALIBRATION TEST SHEET — PRINT AT 100% ACTUAL SIZE (DISABLE FIT-TO-PAGE)",
    )
    meta_font = QFont("Segoe UI", 7.5)
    painter.setFont(meta_font)
    painter.drawText(
        QPointF(px(ox + 15.0), py(oy + 36.0)),
        f"Size: {width_mm:.1f} × {height_mm:.1f} mm  |  Offset: X {ox:+.2f} mm, Y {oy:+.2f} mm  |  "
        f"Printer: {printer_label or '(unspecified)'}  |  {template_label}",
    )

    # Rotation verification labels at 0°, 90°, 180°, 270°
    rot_specs = [
        (0, 15.0, 48.0, "ROT 0°"),
        (90, 50.0, 48.0, "ROT 90°"),
        (180, 80.0, 48.0, "ROT 180°"),
        (270, 115.0, 48.0, "ROT 270°"),
    ]
    for angle, rx, ry, lbl in rot_specs:
        if rx + 22.0 > width_mm or ry + 18.0 > height_mm:
            continue
        tf = TemplateFieldSpec(
            field_key=f"cal_rot_{angle}",
            display_label=lbl,
            x_mm=rx + ox,
            y_mm=ry + oy,
            width_mm=20.0,
            height_mm=8.0,
            font_size_pt=8.0,
            is_bold=True,
            rotation_deg=angle,
            horizontal_alignment="center",
            vertical_alignment="center",
        )
        _draw_rotated_field(painter, field=tf, text=lbl, x_mm=rx + ox, y_mm=ry + oy, dpi_x=dpi_x, dpi_y=dpi_y, draw_debug_box=True)

    # Bottom-right coordinate confirmation label
    painter.drawText(
        QPointF(px(ox + max(10.0, width_mm - 55.0)), py(oy + max(12.0, height_mm - 6.0))),
        f"Check ({width_mm:.1f}, {height_mm:.1f} mm)",
    )
    painter.restore()


def render_template_to_pdf(
    pdf_path: Path,
    template: PrintTemplateSpec,
    data: dict[str, str],
    *,
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
    context: dict[str, object] | None = None,
    include_scan: bool = False,
    is_test_print: bool = False,
    use_sample_fallback: bool = True,
    a4_alignment: A4AlignmentSpec | None = None,
) -> list[str]:
    """Render a template to a fixed physical-size PDF using ``mm_to_points`` (72/25.4)."""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(pdf_path))
    if a4_alignment is not None and a4_alignment.paper_mode.lower() in ("a4", "letter"):
        ox_mm, oy_mm, _, _ = compute_a4_stationery_origin_mm(
            stationery_width_mm=template.width_mm,
            stationery_height_mm=template.height_mm,
            alignment=a4_alignment,
        )
        setup = configure_printer_for_a4_landscape(
            printer,
            stationery_x_mm=ox_mm,
            stationery_y_mm=oy_mm,
            stationery_w_mm=template.width_mm,
            stationery_h_mm=template.height_mm,
        )
    else:
        setup = configure_printer_for_stationery(
            printer,
            width_mm=template.width_mm,
            height_mm=template.height_mm,
            orientation=template.orientation,
        )
    painter = QPainter()
    if not painter.begin(printer):
        raise RuntimeError(f"Could not open PDF painter for {pdf_path}")
    try:
        warnings = render_template_to_painter(
            painter,
            template,
            data,
            offset_x_mm=offset_x_mm,
            offset_y_mm=offset_y_mm,
            dpi_x=setup.dpi_x,
            dpi_y=setup.dpi_y,
            context=context,
            include_scan=include_scan,
            is_test_print=is_test_print,
            use_sample_fallback=use_sample_fallback,
            a4_alignment=a4_alignment,
        )
        return list(setup.warnings) + warnings
    finally:
        painter.end()


def render_calibration_pdf(
    pdf_path: Path,
    *,
    width_mm: float,
    height_mm: float,
    orientation: str = "landscape",
    offset_x_mm: float = 0.0,
    offset_y_mm: float = 0.0,
    printer_label: str = "",
    template_label: str = "",
) -> PrinterSetupResult:
    """Export a physical-scale calibration test sheet PDF."""
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    printer = QPrinter(QPrinter.PrinterMode.HighResolution)
    printer.setOutputFormat(QPrinter.OutputFormat.PdfFormat)
    printer.setOutputFileName(str(pdf_path))
    setup = configure_printer_for_stationery(
        printer,
        width_mm=width_mm,
        height_mm=height_mm,
        orientation=orientation,
    )
    painter = QPainter()
    if not painter.begin(printer):
        raise RuntimeError(f"Could not open PDF painter for {pdf_path}")
    try:
        render_calibration_sheet_to_painter(
            painter,
            width_mm=width_mm,
            height_mm=height_mm,
            offset_x_mm=offset_x_mm,
            offset_y_mm=offset_y_mm,
            dpi_x=setup.dpi_x,
            dpi_y=setup.dpi_y,
            printer_label=printer_label,
            template_label=template_label,
        )
    finally:
        painter.end()
    return setup
