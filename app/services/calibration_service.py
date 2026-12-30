"""Guided calibration history and explicit administrator approval service (Phase 4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.permissions import (
    PERM_CALIBRATION_APPROVE,
    PERM_PRINTERS_MANAGE,
    PERM_TEMPLATES_VIEW,
    AuthenticatedUser,
)
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService
from app.services.printer_profile_service import PrinterProfileService


@dataclass(frozen=True)
class CalibrationRecord:
    id: int
    printer_profile_id: int
    printer_name: str
    template_id: int | None
    template_type: str
    global_x_offset_mm: float
    global_y_offset_mm: float
    template_x_offset_mm: float
    template_y_offset_mm: float
    measured_x_correction_mm: float | None
    measured_y_correction_mm: float | None
    status: str
    notes: str | None
    performed_by_name: str | None
    created_at: str


class CalibrationService:
    """Tracks calibration test prints, measured corrections, and manual approvals."""

    def __init__(
        self,
        db: DatabaseManager,
        profiles: PrinterProfileService,
        audit: AuditService,
    ) -> None:
        self.db = db
        self.profiles = profiles
        self.audit = audit

    def record_test_print(
        self,
        actor: AuthenticatedUser,
        *,
        printer_profile_id: int,
        template_type: str,
        template_id: int | None = None,
        notes: str | None = None,
    ) -> CalibrationRecord:
        actor.require_permission(PERM_TEMPLATES_VIEW)
        profile = self.profiles.get_profile(actor, printer_profile_id)
        t_off = self.profiles.get_template_offset(printer_profile_id, template_type)
        rec_id = self._insert_history(
            printer_profile_id=printer_profile_id,
            template_id=template_id,
            template_type=template_type,
            gx=profile.x_offset_mm,
            gy=profile.y_offset_mm,
            tx=t_off.x_offset_mm,
            ty=t_off.y_offset_mm,
            mx=None,
            my=None,
            status="test_printed",
            notes=notes,
            performed_by=actor.id,
        )
        self.audit.log_event(
            action="calibration_test_printed",
            user_id=actor.id,
            entity_type="calibration",
            entity_id=rec_id,
            details={"printer_profile_id": printer_profile_id, "template_type": template_type},
        )
        return self.list_history(actor, limit=1)[0]

    def apply_correction(
        self,
        actor: AuthenticatedUser,
        *,
        printer_profile_id: int,
        template_type: str,
        measured_x_mm: float,
        measured_y_mm: float,
        scope: str = "template",  # 'global' | 'template'
        template_id: int | None = None,
        notes: str | None = None,
    ) -> CalibrationRecord:
        """Apply measured correction to either global printer offset or template-specific offset.

        Never modifies individual field coordinates.
        """
        actor.require_permission(PERM_PRINTERS_MANAGE)
        profile = self.profiles.get_profile(actor, printer_profile_id)
        t_off = self.profiles.get_template_offset(printer_profile_id, template_type)

        new_gx, new_gy = profile.x_offset_mm, profile.y_offset_mm
        new_tx, new_ty = t_off.x_offset_mm, t_off.y_offset_mm

        if scope == "global":
            new_gx = round(profile.x_offset_mm + measured_x_mm, 3)
            new_gy = round(profile.y_offset_mm + measured_y_mm, 3)
            self.profiles.update_profile(
                actor,
                printer_profile_id,
                profile_name=profile.profile_name,
                printer_name=profile.printer_name,
                x_offset_mm=new_gx,
                y_offset_mm=new_gy,
                default_paper_width_mm=profile.default_paper_width_mm,
                default_paper_height_mm=profile.default_paper_height_mm,
                custom_paper_supported=profile.custom_paper_supported,
                orientation=profile.orientation,
                paper_tray=profile.paper_tray,
                dpi=profile.dpi,
                duplex_preference=profile.duplex_preference,
                feed_notes=profile.feed_notes,
                notes=profile.notes,
                is_active=profile.is_active,
            )
        else:
            new_tx = round(t_off.x_offset_mm + measured_x_mm, 3)
            new_ty = round(t_off.y_offset_mm + measured_y_mm, 3)
            self.profiles.save_template_offset(
                actor,
                printer_profile_id=printer_profile_id,
                template_type=template_type,
                x_offset_mm=new_tx,
                y_offset_mm=new_ty,
                status="in_progress",
            )

        rec_id = self._insert_history(
            printer_profile_id=printer_profile_id,
            template_id=template_id,
            template_type=template_type,
            gx=new_gx,
            gy=new_gy,
            tx=new_tx,
            ty=new_ty,
            mx=measured_x_mm,
            my=measured_y_mm,
            status="adjusted",
            notes=notes or f"Applied {scope} offset correction",
            performed_by=actor.id,
        )
        self.audit.log_event(
            action="calibration_adjusted",
            user_id=actor.id,
            entity_type="calibration",
            entity_id=rec_id,
            details={
                "scope": scope,
                "measured_x_mm": measured_x_mm,
                "measured_y_mm": measured_y_mm,
            },
        )
        return self.list_history(actor, limit=1)[0]

    def approve_calibration(
        self,
        actor: AuthenticatedUser,
        *,
        printer_profile_id: int,
        template_type: str,
        template_id: int | None = None,
        notes: str | None = None,
    ) -> CalibrationRecord:
        """Explicitly mark a printer/template calibration as approved (requires ``calibration.approve``)."""
        actor.require_permission(PERM_CALIBRATION_APPROVE)
        profile = self.profiles.get_profile(actor, printer_profile_id)
        t_off = self.profiles.get_template_offset(printer_profile_id, template_type)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            session.execute(
                text(
                    "UPDATE printer_profiles SET calibration_status = 'approved', "
                    "last_calibrated_at = :now, calibration_approved_by = :uid WHERE id = :id;"
                ),
                {"now": now, "uid": actor.id, "id": printer_profile_id},
            )
            session.execute(
                text(
                    "INSERT INTO template_printer_offsets "
                    "(printer_profile_id, template_type, x_offset_mm, y_offset_mm, "
                    " calibration_status, approved_at, approved_by, updated_at) "
                    "VALUES (:pid, :ttype, :x_off, :y_off, 'approved', :now, :uid, :now) "
                    "ON CONFLICT(printer_profile_id, template_type) DO UPDATE SET "
                    "calibration_status = 'approved', approved_at = excluded.approved_at, "
                    "approved_by = excluded.approved_by, updated_at = excluded.updated_at;"
                ),
                {
                    "pid": printer_profile_id,
                    "ttype": template_type,
                    "x_off": t_off.x_offset_mm,
                    "y_off": t_off.y_offset_mm,
                    "now": now,
                    "uid": actor.id,
                },
            )

        rec_id = self._insert_history(
            printer_profile_id=printer_profile_id,
            template_id=template_id,
            template_type=template_type,
            gx=profile.x_offset_mm,
            gy=profile.y_offset_mm,
            tx=t_off.x_offset_mm,
            ty=t_off.y_offset_mm,
            mx=None,
            my=None,
            status="approved",
            notes=notes or "Calibration approved after physical verification",
            performed_by=actor.id,
        )
        self.audit.log_event(
            action="calibration_approved",
            user_id=actor.id,
            entity_type="calibration",
            entity_id=rec_id,
            details={"printer_profile_id": printer_profile_id, "template_type": template_type},
        )
        return self.list_history(actor, limit=1)[0]

    def list_history(
        self,
        actor: AuthenticatedUser,
        *,
        printer_profile_id: int | None = None,
        limit: int = 200,
    ) -> list[CalibrationRecord]:
        actor.require_permission(PERM_TEMPLATES_VIEW)
        where_sql = "WHERE c.printer_profile_id = :pid" if printer_profile_id is not None else ""
        params: dict[str, object] = {"limit": max(1, min(int(limit), 500))}
        if printer_profile_id is not None:
            params["pid"] = printer_profile_id

        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT c.id, c.printer_profile_id, COALESCE(p.profile_name, p.printer_name), "
                    "       c.template_id, c.template_type, c.global_x_offset_mm, c.global_y_offset_mm, "
                    "       c.template_x_offset_mm, c.template_y_offset_mm, "
                    "       c.measured_x_correction_mm, c.measured_y_correction_mm, "
                    "       c.status, c.notes, u.username, c.created_at "
                    "FROM calibration_history c "
                    "LEFT JOIN printer_profiles p ON p.id = c.printer_profile_id "
                    "LEFT JOIN users u ON u.id = c.performed_by "
                    f"{where_sql} ORDER BY c.id DESC LIMIT :limit;"
                ),
                params,
            ).fetchall()
        return [
            CalibrationRecord(
                id=int(r[0]),
                printer_profile_id=int(r[1]),
                printer_name=str(r[2] or ""),
                template_id=int(r[3]) if r[3] is not None else None,
                template_type=str(r[4]),
                global_x_offset_mm=float(r[5]),
                global_y_offset_mm=float(r[6]),
                template_x_offset_mm=float(r[7]),
                template_y_offset_mm=float(r[8]),
                measured_x_correction_mm=float(r[9]) if r[9] is not None else None,
                measured_y_correction_mm=float(r[10]) if r[10] is not None else None,
                status=str(r[11]),
                notes=str(r[12]) if r[12] else None,
                performed_by_name=str(r[13]) if r[13] else None,
                created_at=str(r[14]),
            )
            for r in rows
        ]

    def _insert_history(
        self,
        *,
        printer_profile_id: int,
        template_id: int | None,
        template_type: str,
        gx: float,
        gy: float,
        tx: float,
        ty: float,
        mx: float | None,
        my: float | None,
        status: str,
        notes: str | None,
        performed_by: int,
    ) -> int:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            res = session.execute(
                text(
                    "INSERT INTO calibration_history "
                    "(printer_profile_id, template_id, template_type, global_x_offset_mm, global_y_offset_mm, "
                    " template_x_offset_mm, template_y_offset_mm, measured_x_correction_mm, measured_y_correction_mm, "
                    " status, notes, performed_by, created_at) "
                    "VALUES (:pid, :tid, :ttype, :gx, :gy, :tx, :ty, :mx, :my, :status, :notes, :uid, :now);"
                ),
                {
                    "pid": printer_profile_id,
                    "tid": template_id,
                    "ttype": template_type,
                    "gx": gx,
                    "gy": gy,
                    "tx": tx,
                    "ty": ty,
                    "mx": mx,
                    "my": my,
                    "status": status,
                    "notes": notes,
                    "uid": performed_by,
                    "now": now,
                },
            )
            return int(res.lastrowid)  # type: ignore[arg-type]
