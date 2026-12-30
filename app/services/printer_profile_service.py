"""Printer profile CRUD and per-template/side offset persistence (Phase 4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.permissions import PERM_PRINTERS_MANAGE, PERM_TEMPLATES_VIEW, AuthenticatedUser
from app.infrastructure.database import DatabaseManager
from app.infrastructure.printing.physical_renderer import A4AlignmentSpec
from app.services.audit_service import AuditService


class PrinterProfileError(ValueError):
    """Raised on invalid printer profile data or unsafe deletion."""


@dataclass(frozen=True)
class PrinterProfile:
    id: int
    profile_name: str
    printer_name: str
    x_offset_mm: float
    y_offset_mm: float
    default_paper_width_mm: float | None
    default_paper_height_mm: float | None
    custom_paper_supported: bool
    orientation: str
    paper_tray: str | None
    dpi: int | None
    duplex_preference: str
    feed_notes: str | None
    is_default: bool
    calibration_status: str
    last_calibrated_at: str | None
    calibration_approved_by: int | None
    notes: str | None
    is_active: bool


@dataclass(frozen=True)
class TemplateOffset:
    printer_profile_id: int
    template_type: str
    x_offset_mm: float
    y_offset_mm: float
    calibration_status: str
    approved_at: str | None
    approved_by: int | None
    updated_at: str | None


class PrinterProfileService:
    """Manages local printer profiles and independent per-layout calibration offsets."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    def list_profiles(self, actor: AuthenticatedUser) -> list[PrinterProfile]:
        actor.require_permission(PERM_TEMPLATES_VIEW)
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT id, COALESCE(profile_name, printer_name), printer_name, "
                    "       x_offset_mm, y_offset_mm, default_paper_width_mm, default_paper_height_mm, "
                    "       custom_paper_supported, orientation, paper_tray, dpi, duplex_preference, "
                    "       feed_notes, is_default, calibration_status, last_calibrated_at, "
                    "       calibration_approved_by, notes, is_active "
                    "FROM printer_profiles ORDER BY is_default DESC, id ASC;"
                )
            ).fetchall()
        return [self._row_to_profile(r) for r in rows]

    def get_profile(self, actor: AuthenticatedUser, profile_id: int) -> PrinterProfile:
        actor.require_permission(PERM_TEMPLATES_VIEW)
        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT id, COALESCE(profile_name, printer_name), printer_name, "
                    "       x_offset_mm, y_offset_mm, default_paper_width_mm, default_paper_height_mm, "
                    "       custom_paper_supported, orientation, paper_tray, dpi, duplex_preference, "
                    "       feed_notes, is_default, calibration_status, last_calibrated_at, "
                    "       calibration_approved_by, notes, is_active "
                    "FROM printer_profiles WHERE id = :id;"
                ),
                {"id": profile_id},
            ).fetchone()
        if row is None:
            raise PrinterProfileError(f"Printer profile #{profile_id} not found.")
        return self._row_to_profile(row)

    def create_profile(
        self,
        actor: AuthenticatedUser,
        *,
        profile_name: str,
        printer_name: str,
        x_offset_mm: float = 0.0,
        y_offset_mm: float = 0.0,
        default_paper_width_mm: float | None = None,
        default_paper_height_mm: float | None = None,
        custom_paper_supported: bool = False,
        orientation: str = "landscape",
        paper_tray: str | None = None,
        dpi: int | None = None,
        duplex_preference: str = "none",
        feed_notes: str | None = None,
        notes: str | None = None,
        set_default: bool = False,
    ) -> PrinterProfile:
        actor.require_permission(PERM_PRINTERS_MANAGE)
        clean_profile = (profile_name or "").strip()
        clean_printer = (printer_name or "").strip()
        if not clean_profile or not clean_printer:
            raise PrinterProfileError("Both profile name and Windows printer name are required.")

        try:
            with self.db.session_scope() as session:
                if set_default:
                    session.execute(text("UPDATE printer_profiles SET is_default = 0;"))
                res = session.execute(
                    text(
                        "INSERT INTO printer_profiles "
                        "(profile_name, printer_name, x_offset_mm, y_offset_mm, "
                        " default_paper_width_mm, default_paper_height_mm, custom_paper_supported, "
                        " orientation, paper_tray, dpi, duplex_preference, feed_notes, "
                        " is_default, calibration_status, notes, is_active) "
                        "VALUES (:profile_name, :printer_name, :x_off, :y_off, :pw, :ph, :custom_ok, "
                        "        :orient, :tray, :dpi, :duplex, :feed_notes, :is_default, "
                        "        'uncalibrated', :notes, 1);"
                    ),
                    {
                        "profile_name": clean_profile,
                        "printer_name": clean_printer,
                        "x_off": float(x_offset_mm),
                        "y_off": float(y_offset_mm),
                        "pw": float(default_paper_width_mm) if default_paper_width_mm else None,
                        "ph": float(default_paper_height_mm) if default_paper_height_mm else None,
                        "custom_ok": 1 if custom_paper_supported else 0,
                        "orient": orientation,
                        "tray": (paper_tray or "").strip() or None,
                        "dpi": int(dpi) if dpi else None,
                        "duplex": duplex_preference,
                        "feed_notes": (feed_notes or "").strip() or None,
                        "is_default": 1 if set_default else 0,
                        "notes": (notes or "").strip() or None,
                    },
                )
                profile_id = int(res.lastrowid)  # type: ignore[arg-type]
        except Exception as exc:
            if "UNIQUE constraint failed" in str(exc):
                raise PrinterProfileError(
                    f"A profile for printer '{clean_printer}' already exists."
                ) from exc
            raise

        self.audit.log_event(
            action="printer_profile_created",
            user_id=actor.id,
            entity_type="printer_profile",
            entity_id=profile_id,
            details={"profile_name": clean_profile, "printer_name": clean_printer},
        )
        return self.get_profile(actor, profile_id)

    def update_profile(
        self,
        actor: AuthenticatedUser,
        profile_id: int,
        *,
        profile_name: str,
        printer_name: str,
        x_offset_mm: float,
        y_offset_mm: float,
        default_paper_width_mm: float | None = None,
        default_paper_height_mm: float | None = None,
        custom_paper_supported: bool = False,
        orientation: str = "landscape",
        paper_tray: str | None = None,
        dpi: int | None = None,
        duplex_preference: str = "none",
        feed_notes: str | None = None,
        notes: str | None = None,
        is_active: bool = True,
    ) -> PrinterProfile:
        actor.require_permission(PERM_PRINTERS_MANAGE)
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "UPDATE printer_profiles SET "
                    "profile_name = :profile_name, printer_name = :printer_name, "
                    "x_offset_mm = :x_off, y_offset_mm = :y_off, "
                    "default_paper_width_mm = :pw, default_paper_height_mm = :ph, "
                    "custom_paper_supported = :custom_ok, orientation = :orient, "
                    "paper_tray = :tray, dpi = :dpi, duplex_preference = :duplex, "
                    "feed_notes = :feed_notes, notes = :notes, is_active = :active "
                    "WHERE id = :id;"
                ),
                {
                    "id": profile_id,
                    "profile_name": profile_name.strip(),
                    "printer_name": printer_name.strip(),
                    "x_off": float(x_offset_mm),
                    "y_off": float(y_offset_mm),
                    "pw": float(default_paper_width_mm) if default_paper_width_mm else None,
                    "ph": float(default_paper_height_mm) if default_paper_height_mm else None,
                    "custom_ok": 1 if custom_paper_supported else 0,
                    "orient": orientation,
                    "tray": (paper_tray or "").strip() or None,
                    "dpi": int(dpi) if dpi else None,
                    "duplex": duplex_preference,
                    "feed_notes": (feed_notes or "").strip() or None,
                    "notes": (notes or "").strip() or None,
                    "active": 1 if is_active else 0,
                },
            )
        self.audit.log_event(
            action="printer_profile_updated",
            user_id=actor.id,
            entity_type="printer_profile",
            entity_id=profile_id,
            details={"x_offset_mm": float(x_offset_mm), "y_offset_mm": float(y_offset_mm)},
        )
        return self.get_profile(actor, profile_id)

    def set_default_profile(self, actor: AuthenticatedUser, profile_id: int) -> PrinterProfile:
        actor.require_permission(PERM_PRINTERS_MANAGE)
        with self.db.session_scope() as session:
            session.execute(text("UPDATE printer_profiles SET is_default = 0;"))
            session.execute(
                text("UPDATE printer_profiles SET is_default = 1 WHERE id = :id;"),
                {"id": profile_id},
            )
        self.audit.log_event(
            action="printer_profile_set_default",
            user_id=actor.id,
            entity_type="printer_profile",
            entity_id=profile_id,
        )
        return self.get_profile(actor, profile_id)

    def delete_profile(self, actor: AuthenticatedUser, profile_id: int) -> None:
        actor.require_permission(PERM_PRINTERS_MANAGE)
        with self.db.session_scope() as session:
            jobs = int(
                session.execute(
                    text("SELECT COUNT(*) FROM print_jobs WHERE printer_profile_id = :id;"),
                    {"id": profile_id},
                ).scalar_one()
            )
            if jobs > 0:
                raise PrinterProfileError(
                    f"Cannot delete profile — referenced by {jobs} print history record(s)."
                )
            session.execute(text("DELETE FROM printer_profiles WHERE id = :id;"), {"id": profile_id})
        self.audit.log_event(
            action="printer_profile_deleted",
            user_id=actor.id,
            entity_type="printer_profile",
            entity_id=profile_id,
        )

    def get_template_offset(
        self,
        printer_profile_id: int,
        template_type: str,
    ) -> TemplateOffset:
        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT printer_profile_id, template_type, x_offset_mm, y_offset_mm, "
                    "       calibration_status, approved_at, approved_by, updated_at "
                    "FROM template_printer_offsets "
                    "WHERE printer_profile_id = :pid AND template_type = :ttype;"
                ),
                {"pid": printer_profile_id, "ttype": template_type},
            ).fetchone()
        if row is None:
            return TemplateOffset(
                printer_profile_id=printer_profile_id,
                template_type=template_type,
                x_offset_mm=0.0,
                y_offset_mm=0.0,
                calibration_status="uncalibrated",
                approved_at=None,
                approved_by=None,
                updated_at=None,
            )
        return TemplateOffset(
            printer_profile_id=int(row[0]),
            template_type=str(row[1]),
            x_offset_mm=float(row[2]),
            y_offset_mm=float(row[3]),
            calibration_status=str(row[4]),
            approved_at=str(row[5]) if row[5] else None,
            approved_by=int(row[6]) if row[6] is not None else None,
            updated_at=str(row[7]) if row[7] else None,
        )

    def get_a4_alignment(
        self,
        printer_profile_id: int,
        template_type: str,
    ) -> A4AlignmentSpec:
        """Load persisted A4 alignment settings for a printer + stationery layout."""
        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT paper_mode, a4_h_align, a4_v_align, "
                    "       a4_margin_left_mm, a4_margin_right_mm, a4_margin_top_mm, a4_margin_bottom_mm, "
                    "       a4_orientation, a4_rotation_deg "
                    "FROM template_printer_offsets "
                    "WHERE printer_profile_id = :pid AND template_type = :ttype;"
                ),
                {"pid": printer_profile_id, "ttype": template_type},
            ).fetchone()
        if row is None:
            return A4AlignmentSpec()
        return A4AlignmentSpec(
            paper_mode=str(row[0] or "stationery"),
            h_align=str(row[1] or "left"),
            v_align=str(row[2] or "top"),
            margin_left_mm=float(row[3] or 0.0),
            margin_right_mm=float(row[4] or 0.0),
            margin_top_mm=float(row[5] or 0.0),
            margin_bottom_mm=float(row[6] or 0.0),
            orientation=str(row[7] or "portrait"),
            rotation_deg=int(row[8] or 0),
        )

    def save_a4_alignment(
        self,
        actor: AuthenticatedUser,
        *,
        printer_profile_id: int,
        template_type: str,
        alignment: A4AlignmentSpec,
    ) -> A4AlignmentSpec:
        """Persist A4 alignment settings per printer + stationery layout without altering calibration offsets."""
        actor.require_permission(PERM_PRINTERS_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO template_printer_offsets "
                    "(printer_profile_id, template_type, x_offset_mm, y_offset_mm, calibration_status, "
                    " paper_mode, a4_h_align, a4_v_align, a4_margin_left_mm, a4_margin_right_mm, "
                    " a4_margin_top_mm, a4_margin_bottom_mm, a4_orientation, a4_rotation_deg, updated_at) "
                    "VALUES (:pid, :ttype, 0.0, 0.0, 'uncalibrated', "
                    "        :pmode, :halign, :valign, :ml, :mr, :mt, :mb, :orient, :rot, :now) "
                    "ON CONFLICT(printer_profile_id, template_type) DO UPDATE SET "
                    "paper_mode = excluded.paper_mode, "
                    "a4_h_align = excluded.a4_h_align, "
                    "a4_v_align = excluded.a4_v_align, "
                    "a4_margin_left_mm = excluded.a4_margin_left_mm, "
                    "a4_margin_right_mm = excluded.a4_margin_right_mm, "
                    "a4_margin_top_mm = excluded.a4_margin_top_mm, "
                    "a4_margin_bottom_mm = excluded.a4_margin_bottom_mm, "
                    "a4_orientation = excluded.a4_orientation, "
                    "a4_rotation_deg = excluded.a4_rotation_deg, "
                    "updated_at = excluded.updated_at;"
                ),
                {
                    "pid": printer_profile_id,
                    "ttype": template_type,
                    "pmode": alignment.paper_mode,
                    "halign": alignment.h_align,
                    "valign": alignment.v_align,
                    "ml": float(alignment.margin_left_mm),
                    "mr": float(alignment.margin_right_mm),
                    "mt": float(alignment.margin_top_mm),
                    "mb": float(alignment.margin_bottom_mm),
                    "orient": alignment.orientation,
                    "rot": int(alignment.rotation_deg) % 360,
                    "now": now,
                },
            )
        return self.get_a4_alignment(printer_profile_id, template_type)

    def reset_a4_alignment(
        self,
        actor: AuthenticatedUser,
        *,
        printer_profile_id: int,
        template_type: str,
    ) -> A4AlignmentSpec:
        """Reset A4 alignment settings to default (stationery mode, left/top, 0 margins)."""
        return self.save_a4_alignment(
            actor,
            printer_profile_id=printer_profile_id,
            template_type=template_type,
            alignment=A4AlignmentSpec(),
        )

    def save_template_offset(
        self,
        actor: AuthenticatedUser,
        *,
        printer_profile_id: int,
        template_type: str,
        x_offset_mm: float,
        y_offset_mm: float,
        status: str = "in_progress",
    ) -> TemplateOffset:
        actor.require_permission(PERM_PRINTERS_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO template_printer_offsets "
                    "(printer_profile_id, template_type, x_offset_mm, y_offset_mm, calibration_status, updated_at) "
                    "VALUES (:pid, :ttype, :x_off, :y_off, :status, :now) "
                    "ON CONFLICT(printer_profile_id, template_type) DO UPDATE SET "
                    "x_offset_mm = excluded.x_offset_mm, "
                    "y_offset_mm = excluded.y_offset_mm, "
                    "calibration_status = excluded.calibration_status, "
                    "updated_at = excluded.updated_at;"
                ),
                {
                    "pid": printer_profile_id,
                    "ttype": template_type,
                    "x_off": float(x_offset_mm),
                    "y_off": float(y_offset_mm),
                    "status": status,
                    "now": now,
                },
            )
        return self.get_template_offset(printer_profile_id, template_type)

    def compute_total_offset(
        self,
        printer_profile_id: int,
        template_type: str,
    ) -> tuple[float, float]:
        """Return ``(global_x + template_x, global_y + template_y)`` in mm."""
        with self.db.session_scope() as session:
            p = session.execute(
                text("SELECT x_offset_mm, y_offset_mm FROM printer_profiles WHERE id = :id;"),
                {"id": printer_profile_id},
            ).fetchone()
            t = session.execute(
                text(
                    "SELECT x_offset_mm, y_offset_mm FROM template_printer_offsets "
                    "WHERE printer_profile_id = :pid AND template_type = :ttype;"
                ),
                {"pid": printer_profile_id, "ttype": template_type},
            ).fetchone()
        gx, gy = (float(p[0]), float(p[1])) if p else (0.0, 0.0)
        tx, ty = (float(t[0]), float(t[1])) if t else (0.0, 0.0)
        return (round(gx + tx, 3), round(gy + ty, 3))

    @staticmethod
    def _row_to_profile(r) -> PrinterProfile:
        return PrinterProfile(
            id=int(r[0]),
            profile_name=str(r[1]),
            printer_name=str(r[2]),
            x_offset_mm=float(r[3]),
            y_offset_mm=float(r[4]),
            default_paper_width_mm=float(r[5]) if r[5] is not None else None,
            default_paper_height_mm=float(r[6]) if r[6] is not None else None,
            custom_paper_supported=bool(r[7]),
            orientation=str(r[8]),
            paper_tray=str(r[9]) if r[9] else None,
            dpi=int(r[10]) if r[10] is not None else None,
            duplex_preference=str(r[11]),
            feed_notes=str(r[12]) if r[12] else None,
            is_default=bool(r[13]),
            calibration_status=str(r[14]),
            last_calibrated_at=str(r[15]) if r[15] else None,
            calibration_approved_by=int(r[16]) if r[16] is not None else None,
            notes=str(r[17]) if r[17] else None,
            is_active=bool(r[18]),
        )
