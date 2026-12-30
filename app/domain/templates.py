"""Canonical stationery template models, field catalogue, rotation, and mm coordinate helpers.

Physical stationery structure (3 physical formats, 4 layouts):
- Donation Receipt (DR): 171 mm × 130 mm (pre-printed serial number, never regenerated)
- Shared Voucher Paper: 190 mm × 126 mm (shared by Cash Voucher CP, Bank Voucher BP, Receipt BR)
- Cheque: 213.5 mm × 94 mm (two separate layouts: Front and Reverse)

Coordinate convention:
- Origin (0, 0) is the top-left corner of the physical stationery.
- X increases right; Y increases down.
- All stored coordinates and dimensions are floating-point millimetres (mm).
- Zooming only affects screen rendering scale (px/mm), never stored mm values.
- PDF/point conversion: 1 mm = 72 / 25.4 points.
"""

from __future__ import annotations

from dataclasses import dataclass, field

# Canonical device-independent screen scale at 100% zoom (CSS 96 DPI: 96 / 25.4 px per mm).
BASE_PX_PER_MM = 96.0 / 25.4
PT_PER_MM = 72.0 / 25.4

# Physical stationery formats (3) and layouts presented in the Designer (4).
# Receipt Voucher is NOT a separate physical stationery type; it shares Shared Voucher Paper.
STATIONERY_TYPES: tuple[tuple[str, str], ...] = (
    ("donation_receipt", "Donation Receipt — DR (171 × 130 mm)"),
    ("payment_voucher", "Shared Voucher Paper — CP / BP / BR (190 × 126 mm)"),
    ("cheque_front", "Cheque — Front (213.5 × 94 mm)"),
    ("cheque_back", "Cheque — Reverse / Back (213.5 × 94 mm)"),
)

STATIONERY_TYPE_LABELS: dict[str, str] = {
    "donation_receipt": "Donation Receipt",
    "payment_voucher": "Shared Voucher (CP / BP / BR)",
    "receipt_voucher": "Shared Voucher (Legacy BR)",
    "cheque_front": "Cheque Front",
    "cheque_back": "Cheque Reverse",
}

STATIONERY_FORMAT_MAP: dict[str, tuple[str, str]] = {
    "donation_receipt": ("donation_receipt", "single"),
    "payment_voucher": ("shared_voucher", "single"),
    "receipt_voucher": ("shared_voucher", "single"),
    "cheque_front": ("cheque", "front"),
    "cheque_back": ("cheque", "reverse"),
}

# Reference physical measurements supplied by the trust (shown as guidance hints only).
KNOWN_STATIONERY_DIMENSIONS_MM: dict[str, tuple[float, float]] = {
    "donation_receipt": (171.0, 130.0),
    "payment_voucher": (190.0, 126.0),
    "cheque_front": (213.5, 94.0),
    "cheque_back": (213.5, 94.0),
}

# User-facing document categories for rendering/preview on the 3 physical formats.
# Business scope: Donation Receipt (DR), Cash Voucher (CP), Bank Voucher (BP), Cheque (Front/Back).
DOCUMENT_CATEGORIES: tuple[tuple[str, str], ...] = (
    ("DR", "Donation Receipt (DR)"),
    ("CP", "Cash Payment Voucher (CP)"),
    ("BP", "Bank Payment Voucher (BP)"),
    ("cheque_front", "Cheque — Front"),
    ("cheque_back", "Cheque — Reverse"),
)

CATEGORY_DEFAULT_HEADINGS: dict[str, str] = {
    "CP": "CASH PAYMENT VOUCHER",
    "BP": "BANK PAYMENT VOUCHER",
    "BR": "RECEIPT VOUCHER",
}

CATEGORY_TO_TEMPLATE_TYPE: dict[str, str] = {
    "DR": "donation_receipt",
    "CP": "payment_voucher",
    "BP": "payment_voucher",
    "BR": "payment_voucher",
    "cheque_front": "cheque_front",
    "cheque_back": "cheque_back",
}

TEMPLATE_TYPE_TO_CATEGORIES: dict[str, tuple[str, ...]] = {
    "donation_receipt": ("DR",),
    "payment_voucher": ("CP", "BP"),
    "cheque_front": ("cheque_front",),
    "cheque_back": ("cheque_back",),
}


def is_category_compatible_with_template(document_category: str, template_type: str) -> bool:
    """Return True iff ``document_category`` may be rendered onto ``template_type``."""
    expected = CATEGORY_TO_TEMPLATE_TYPE.get(document_category)
    return expected is not None and expected == template_type

VALID_STATIONERY_TYPES: frozenset[str] = frozenset(
    {"donation_receipt", "payment_voucher", "cheque_front", "cheque_back"}
)

VALID_ORIENTATIONS: tuple[str, ...] = ("portrait", "landscape")
VALID_TEMPLATE_STATUSES: tuple[str, ...] = ("draft", "approved", "archived")
VALID_H_ALIGNMENTS: tuple[str, ...] = ("left", "center", "right")
VALID_V_ALIGNMENTS: tuple[str, ...] = ("top", "center", "bottom")
VALID_WRAP_MODES: tuple[str, ...] = ("none", "word")
VALID_ROTATIONS: tuple[int, ...] = (0, 90, 180, 270)
SUPPORTED_SCAN_EXTENSIONS: frozenset[str] = frozenset({".png", ".jpg", ".jpeg"})

VISIBILITY_CONDITIONS: tuple[tuple[str, str], ...] = (
    ("always", "Always Visible"),
    ("cp_only", "Cash Voucher (CP) Only"),
    ("bp_only", "Bank Voucher (BP) Only"),
    ("br_only", "Receipt Voucher (BR) Only"),
    ("crossing_enabled", "Only When Crossing Enabled"),
    ("institution_only", "Only For Institution Cheques"),
)
VALID_VISIBILITY_CONDITIONS: frozenset[str] = frozenset(k for k, _ in VISIBILITY_CONDITIONS)


def stationery_type_label(template_type: str) -> str:
    return STATIONERY_TYPE_LABELS.get(template_type, template_type.replace("_", " ").title())


def format_and_side_for_type(template_type: str) -> tuple[str, str]:
    return STATIONERY_FORMAT_MAP.get(template_type, ("shared_voucher", "single"))


def normalize_rotation(angle: int) -> int:
    """Validate and return one of the supported rotation angles (0, 90, 180, 270)."""
    val = int(angle) % 360
    if val not in VALID_ROTATIONS:
        raise ValueError(f"Unsupported rotation angle: {angle}. Allowed: 0, 90, 180, 270.")
    return val


def parse_crossing_style(format_pattern: str | None) -> tuple[float, float]:
    """Parse ``angle=-30;spacing=5.5`` from ``format_pattern`` for ``crossing_mark``."""
    angle = -30.0
    spacing = 5.5
    if not format_pattern:
        return angle, spacing
    for part in str(format_pattern).split(";"):
        if "=" not in part:
            continue
        k, v = part.split("=", 1)
        k = k.strip().lower()
        try:
            if k == "angle":
                angle = max(-85.0, min(85.0, float(v.strip())))
            elif k == "spacing":
                spacing = max(2.0, min(20.0, float(v.strip())))
        except ValueError:
            continue
    return angle, spacing


def format_crossing_style(angle_deg: float, spacing_mm: float) -> str:
    return f"angle={angle_deg:.1f};spacing={spacing_mm:.1f}"


@dataclass(frozen=True)
class FieldDefinition:
    """Reusable field definition (no hardcoded position on any form)."""

    field_key: str
    display_label: str
    default_sample: str
    default_width_mm: float
    default_height_mm: float


REUSABLE_FIELDS: tuple[FieldDefinition, ...] = (
    FieldDefinition("voucher_heading", "Voucher Heading", "CASH PAYMENT VOUCHER", 75.0, 8.0),
    FieldDefinition("donor_name", "Donor Name", "Sample Donor Name", 60.0, 8.0),
    FieldDefinition("date", "Date", "01-04-2026", 30.0, 7.0),
    FieldDefinition("receipt_number", "Receipt Number (Pre-printed ref)", "REF", 32.0, 7.0),
    FieldDefinition("amount_digits", "Amount in Digits", "10,000.00", 35.0, 8.0),
    FieldDefinition("amount_words", "Amount in Words", "Rupees Ten Thousand Only", 90.0, 12.0),
    FieldDefinition("payment_mode", "Payment Mode", "Cheque", 32.0, 7.0),
    FieldDefinition("cheque_number", "Cheque / Ref Number", "000123", 32.0, 7.0),
    FieldDefinition("bank_name", "Bank Name", "Bank Name", 55.0, 7.0),
    FieldDefinition("payee", "Payee / Received From", "Payee Name", 70.0, 8.0),
    FieldDefinition("crossing_mark", "Crossing Mark (A/C Payee)", "A/C PAYEE ONLY", 34.0, 7.0),
    FieldDefinition("student_name", "Student Name", "Student Name", 60.0, 7.0),
    FieldDefinition("class_name", "Class", "Class / Course", 30.0, 7.0),
    FieldDefinition("remarks", "Remarks / Fee Term", "Term I Fee", 70.0, 12.0),
    FieldDefinition("voucher_number", "Voucher Number", "CP/001", 32.0, 7.0),
    FieldDefinition("expense_head", "Expense Head", "Office Expenses", 45.0, 7.0),
    FieldDefinition("description", "Description / Purpose", "Donation towards Trust Activities", 80.0, 14.0),
)

REUSABLE_FIELD_MAP: dict[str, FieldDefinition] = {f.field_key: f for f in REUSABLE_FIELDS}


@dataclass
class TemplateFieldSpec:
    """Editable physical layout, typography, rotation & visibility spec for one field."""

    field_key: str
    display_label: str
    x_mm: float
    y_mm: float
    width_mm: float
    height_mm: float
    field_type: str = "data"  # 'data' | 'static_text'
    font_family: str = "Segoe UI"
    font_size_pt: float = 10.0
    is_bold: bool = False
    is_italic: bool = False
    rotation_deg: int = 0
    horizontal_alignment: str = "left"
    vertical_alignment: str = "top"
    wrap_mode: str = "word"
    line_spacing: float = 1.0
    max_lines: int | None = None
    is_visible: bool = True
    visibility_condition: str = "always"
    sample_text: str = ""
    format_pattern: str = ""
    z_order: int = 0
    id: int | None = None

    def preview_text(self) -> str:
        if self.sample_text:
            return self.sample_text
        if self.field_type == "static_text":
            return self.display_label or "Text"
        defn = REUSABLE_FIELD_MAP.get(self.field_key)
        return defn.default_sample if defn else self.display_label or self.field_key

    def is_visible_for_context(self, context: dict[str, object]) -> bool:
        """Evaluate visibility rules for a given document category/flags context."""
        if not self.is_visible:
            return False
        cond = self.visibility_condition or "always"
        doc_cat = str(context.get("document_category", "")).upper()
        if cond == "always":
            return True
        if cond == "cp_only":
            return doc_cat == "CP"
        if cond == "bp_only":
            return doc_cat == "BP"
        if cond == "br_only":
            return doc_cat == "BR"
        if cond == "crossing_enabled":
            return bool(context.get("crossing_enabled", False))
        if cond == "institution_only":
            return bool(context.get("is_institution", False))
        return True

    def clone(self, *, new_key: str | None = None, offset_mm: float = 0.0) -> "TemplateFieldSpec":
        return TemplateFieldSpec(
            id=None,
            field_key=new_key or self.field_key,
            display_label=self.display_label,
            x_mm=round(self.x_mm + offset_mm, 2),
            y_mm=round(self.y_mm + offset_mm, 2),
            width_mm=self.width_mm,
            height_mm=self.height_mm,
            field_type=self.field_type,
            font_family=self.font_family,
            font_size_pt=self.font_size_pt,
            is_bold=self.is_bold,
            is_italic=self.is_italic,
            rotation_deg=self.rotation_deg,
            horizontal_alignment=self.horizontal_alignment,
            vertical_alignment=self.vertical_alignment,
            wrap_mode=self.wrap_mode,
            line_spacing=self.line_spacing,
            max_lines=self.max_lines,
            is_visible=self.is_visible,
            visibility_condition=self.visibility_condition,
            sample_text=self.sample_text,
            format_pattern=self.format_pattern,
            z_order=self.z_order,
        )


@dataclass
class PrintTemplateSpec:
    """Complete template metadata plus ordered list of fields."""

    id: int | None
    template_type: str
    version_number: int
    template_name: str
    width_mm: float
    height_mm: float
    orientation: str
    stationery_format: str = "shared_voucher"
    layout_side: str = "single"
    reference_image_path: str | None = None
    scan_rotation_deg: int = 0
    status: str = "draft"
    is_active: bool = False
    notes: str | None = None
    created_by: int | None = None
    updated_by: int | None = None
    approved_by: int | None = None
    created_at: str | None = None
    updated_at: str | None = None
    approved_at: str | None = None
    fields: list[TemplateFieldSpec] = field(default_factory=list)

    @property
    def type_display(self) -> str:
        return stationery_type_label(self.template_type)


@dataclass(frozen=True)
class FieldWarning:
    """Boundary or overlap validation warning for the template editor."""

    kind: str  # 'boundary' | 'overlap' | 'size'
    field_keys: tuple[str, ...]
    message: str


def mm_to_px(mm: float, zoom: float = 1.0, px_per_mm: float = BASE_PX_PER_MM) -> float:
    """Convert canonical millimetres to screen pixels at a given zoom factor."""
    return mm * px_per_mm * zoom


def px_to_mm(px: float, zoom: float = 1.0, px_per_mm: float = BASE_PX_PER_MM) -> float:
    """Convert screen pixels at a given zoom factor back to canonical millimetres."""
    divisor = px_per_mm * zoom
    if divisor == 0:
        raise ValueError("Zoom and px_per_mm must be non-zero.")
    return px / divisor


def mm_to_points(mm: float) -> float:
    """Convert physical millimetres to PDF/typographic points (1 mm = 72 / 25.4 pt)."""
    return mm * PT_PER_MM


def mm_to_device_units(mm: float, dpi: float) -> float:
    """Convert physical millimetres to printer device dots at the reported DPI."""
    if dpi <= 0:
        raise ValueError("Printer DPI must be positive.")
    return mm * dpi / 25.4


def snap_mm(value_mm: float, grid_spacing_mm: float) -> float:
    """Snap a millimetre coordinate to the nearest grid interval."""
    if grid_spacing_mm <= 0:
        return round(value_mm, 2)
    return round(round(value_mm / grid_spacing_mm) * grid_spacing_mm, 2)


def validate_dimensions(width_mm: float, height_mm: float) -> None:
    """Reject missing, zero, or negative physical stationery dimensions."""
    if width_mm is None or height_mm is None:
        raise ValueError("Paper width and height in millimetres are required.")
    if width_mm <= 0 or height_mm <= 0:
        raise ValueError("Paper width and height must both be greater than 0 mm.")
    if width_mm > 1000 or height_mm > 1000:
        raise ValueError("Paper dimensions exceed the supported maximum (1000 mm).")


def effective_bounds_mm(f: TemplateFieldSpec) -> tuple[float, float, float, float]:
    """Return axis-aligned bounding box (x, y, w, h) in mm accounting for center rotation."""
    if f.rotation_deg in (90, 270):
        cx = f.x_mm + f.width_mm / 2.0
        cy = f.y_mm + f.height_mm / 2.0
        return (cx - f.height_mm / 2.0, cy - f.width_mm / 2.0, f.height_mm, f.width_mm)
    return (f.x_mm, f.y_mm, f.width_mm, f.height_mm)


def detect_boundary_warnings(
    template_width_mm: float,
    template_height_mm: float,
    fields: list[TemplateFieldSpec],
    *,
    tolerance_mm: float = 0.05,
) -> list[FieldWarning]:
    """Return warnings for fields extending outside the physical stationery bounds."""
    warnings: list[FieldWarning] = []
    for f in fields:
        if not f.is_visible:
            continue
        if f.width_mm <= 0 or f.height_mm <= 0:
            warnings.append(
                FieldWarning(
                    kind="size",
                    field_keys=(f.field_key,),
                    message=f"'{f.display_label}' has non-positive width or height.",
                )
            )
            continue
        bx, by, bw, bh = effective_bounds_mm(f)
        if (
            bx < -tolerance_mm
            or by < -tolerance_mm
            or (bx + bw) > (template_width_mm + tolerance_mm)
            or (by + bh) > (template_height_mm + tolerance_mm)
        ):
            warnings.append(
                FieldWarning(
                    kind="boundary",
                    field_keys=(f.field_key,),
                    message=(
                        f"'{f.display_label}' extends outside page bounds "
                        f"({template_width_mm:.1f} × {template_height_mm:.1f} mm)."
                    ),
                )
            )
    return warnings


def detect_overlapping_fields(
    fields: list[TemplateFieldSpec],
    *,
    tolerance_mm: float = 0.05,
) -> list[FieldWarning]:
    """Return warnings for pairs of visible fields whose bounding boxes overlap."""
    visible = [f for f in fields if f.is_visible and f.width_mm > 0 and f.height_mm > 0]
    warnings: list[FieldWarning] = []
    for i in range(len(visible)):
        a = visible[i]
        ax, ay, aw, ah = effective_bounds_mm(a)
        for j in range(i + 1, len(visible)):
            b = visible[j]
            bx, by, bw, bh = effective_bounds_mm(b)
            overlap_x = min(ax + aw, bx + bw) - max(ax, bx)
            overlap_y = min(ay + ah, by + bh) - max(ay, by)
            if overlap_x > tolerance_mm and overlap_y > tolerance_mm:
                warnings.append(
                    FieldWarning(
                        kind="overlap",
                        field_keys=(a.field_key, b.field_key),
                        message=f"'{a.display_label}' overlaps '{b.display_label}'.",
                    )
                )
    return warnings
