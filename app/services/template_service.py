"""Service layer for stationery templates, versioning, safe deletion, and scan uploads.

Stores uploaded PNG/JPG/JPEG scans unmodified inside the application data directory.
Supports the 3 physical stationery formats (4 layouts):
- Donation Receipt (DR) — 171 × 130 mm
- Shared Voucher Paper (CP / BP / BR) — 190 × 126 mm
- Cheque Front / Cheque Reverse — 213.5 × 94 mm
"""

from __future__ import annotations

import logging
import shutil
import uuid
from datetime import datetime, timezone
from pathlib import Path

from PIL import Image, UnidentifiedImageError
from sqlalchemy import text

from app.core.config import AppConfig
from app.core.permissions import (
    PERM_TEMPLATES_MANAGE,
    PERM_TEMPLATES_VIEW,
    AuthenticatedUser,
)
from app.domain.templates import (
    SUPPORTED_SCAN_EXTENSIONS,
    VALID_ORIENTATIONS,
    VALID_STATIONERY_TYPES,
    VALID_VISIBILITY_CONDITIONS,
    PrintTemplateSpec,
    TemplateFieldSpec,
    format_and_side_for_type,
    normalize_rotation,
    validate_dimensions,
)
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService

logger = logging.getLogger("vishvadaan.templates")


class TemplateError(ValueError):
    """Raised when template validation, scan upload, deletion, or state transition fails."""


class TemplateService:
    """Manages persistent stationery templates, field layouts, scans, and versions."""

    def __init__(
        self,
        config: AppConfig,
        db: DatabaseManager,
        audit: AuditService,
    ) -> None:
        self.config = config
        self.db = db
        self.audit = audit
        self.scans_dir = config.paths.templates_dir / "scans"

    def store_reference_scan(
        self,
        actor: AuthenticatedUser,
        source_path: Path,
    ) -> Path:
        """Validate and copy a PNG/JPG/JPEG scan unmodified into app-data storage."""
        actor.require_permission(PERM_TEMPLATES_MANAGE)
        src = Path(source_path)
        if not src.is_file():
            raise TemplateError(f"Scan file does not exist: {src}")

        ext = src.suffix.lower()
        if ext not in SUPPORTED_SCAN_EXTENSIONS:
            raise TemplateError(
                f"Unsupported scan format '{src.suffix}'. Use PNG, JPG, or JPEG."
            )

        # Verify image readability without altering or rotating the source file.
        try:
            with Image.open(src) as img:
                img.verify()
        except (UnidentifiedImageError, OSError) as exc:
            raise TemplateError(f"Could not read image file: {exc}") from exc

        self.scans_dir.mkdir(parents=True, exist_ok=True)
        dest_name = f"scan_{uuid.uuid4().hex}{ext}"
        dest = self.scans_dir / dest_name
        shutil.copy2(src, dest)

        self.audit.log_event(
            action="template_scan_uploaded",
            user_id=actor.id,
            entity_type="template_scan",
            details={"original_name": src.name, "stored_name": dest_name},
        )
        return dest

    def list_templates(
        self,
        actor: AuthenticatedUser,
        *,
        template_type: str | None = None,
        include_archived: bool = True,
    ) -> list[PrintTemplateSpec]:
        """List saved templates (metadata only; call ``get_template`` for fields)."""
        actor.require_permission(PERM_TEMPLATES_VIEW)
        clauses: list[str] = []
        params: dict[str, object] = {}
        if template_type is not None:
            clauses.append("template_type = :template_type")
            params["template_type"] = template_type
        if not include_archived:
            clauses.append("status != 'archived'")
        where_sql = f"WHERE {' AND '.join(clauses)}" if clauses else ""

        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT id, template_type, version_number, template_name, width_mm, height_mm, "
                    "       reference_image_path, scan_rotation_deg, orientation, stationery_format, layout_side, "
                    "       status, is_active, notes, "
                    "       created_by, updated_by, approved_by, created_at, updated_at, approved_at "
                    f"FROM print_templates {where_sql} "
                    "ORDER BY template_type ASC, version_number DESC;"
                ),
                params,
            ).fetchall()
        return [self._row_to_template(r, fields=[]) for r in rows]

    def get_active_template(
        self,
        actor: AuthenticatedUser,
        template_type: str,
    ) -> PrintTemplateSpec | None:
        """Return the currently active approved template for ``template_type``, if any."""
        actor.require_permission(PERM_TEMPLATES_VIEW)
        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT id FROM print_templates "
                    "WHERE template_type = :template_type AND is_active = 1 AND status = 'approved' "
                    "LIMIT 1;"
                ),
                {"template_type": template_type},
            ).fetchone()
        if row is None:
            return None
        return self.get_template(actor, int(row[0]))

    def get_template(self, actor: AuthenticatedUser, template_id: int) -> PrintTemplateSpec:
        """Load a single template with all ordered field definitions."""
        actor.require_permission(PERM_TEMPLATES_VIEW)
        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT id, template_type, version_number, template_name, width_mm, height_mm, "
                    "       reference_image_path, scan_rotation_deg, orientation, stationery_format, layout_side, "
                    "       status, is_active, notes, "
                    "       created_by, updated_by, approved_by, created_at, updated_at, approved_at "
                    "FROM print_templates WHERE id = :id;"
                ),
                {"id": template_id},
            ).fetchone()
            if row is None:
                raise TemplateError(f"Template #{template_id} not found.")

            field_rows = session.execute(
                text(
                    "SELECT id, field_key, display_label, field_type, x_mm, y_mm, width_mm, height_mm, "
                    "       font_family, font_size_pt, is_bold, is_italic, rotation_deg, "
                    "       horizontal_alignment, vertical_alignment, wrap_mode, "
                    "       line_spacing, max_lines, is_visible, visibility_condition, "
                    "       sample_text, format_pattern, z_order "
                    "FROM template_fields WHERE template_id = :id "
                    "ORDER BY z_order ASC, id ASC;"
                ),
                {"id": template_id},
            ).fetchall()

        fields = [self._row_to_field(fr) for fr in field_rows]
        return self._row_to_template(row, fields=fields)

    def count_print_jobs_for_template(self, template_id: int) -> int:
        with self.db.session_scope() as session:
            count = session.execute(
                text("SELECT COUNT(*) FROM print_jobs WHERE template_id = :id;"),
                {"id": template_id},
            ).scalar_one()
        return int(count)

    def create_template(
        self,
        actor: AuthenticatedUser,
        *,
        template_name: str,
        template_type: str,
        width_mm: float,
        height_mm: float,
        orientation: str,
        reference_image_path: str | None = None,
        scan_rotation_deg: int = 0,
        notes: str | None = None,
        fields: list[TemplateFieldSpec] | None = None,
    ) -> PrintTemplateSpec:
        """Create a new draft template with an auto-incremented version per stationery layout."""
        actor.require_permission(PERM_TEMPLATES_MANAGE)
        clean_name = (template_name or "").strip()
        if not clean_name:
            raise TemplateError("Template name is required.")
        if template_type not in VALID_STATIONERY_TYPES:
            raise TemplateError(
                f"Invalid stationery layout: {template_type!r}. "
                "Use Donation Receipt, Shared Voucher (CP/BP/BR), Cheque Front, or Cheque Reverse."
            )
        validate_dimensions(width_mm, height_mm)
        if orientation not in VALID_ORIENTATIONS:
            raise TemplateError(f"Invalid orientation: {orientation!r}")
        clean_scan_rot = normalize_rotation(scan_rotation_deg)

        stationery_format, layout_side = format_and_side_for_type(template_type)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            next_ver = session.execute(
                text(
                    "SELECT COALESCE(MAX(version_number), 0) + 1 "
                    "FROM print_templates WHERE template_type = :template_type;"
                ),
                {"template_type": template_type},
            ).scalar_one()

            res = session.execute(
                text(
                    "INSERT INTO print_templates "
                    "(template_type, version_number, template_name, width_mm, height_mm, "
                    " reference_image_path, scan_rotation_deg, orientation, stationery_format, layout_side, "
                    " status, is_active, notes, created_by, updated_by, created_at, updated_at) "
                    "VALUES (:template_type, :version_number, :template_name, :width_mm, :height_mm, "
                    "        :ref_path, :scan_rot, :orientation, :stationery_format, :layout_side, "
                    "        'draft', 0, :notes, :actor_id, :actor_id, :now, :now);"
                ),
                {
                    "template_type": template_type,
                    "version_number": int(next_ver),
                    "template_name": clean_name,
                    "width_mm": float(width_mm),
                    "height_mm": float(height_mm),
                    "ref_path": reference_image_path,
                    "scan_rot": clean_scan_rot,
                    "orientation": orientation,
                    "stationery_format": stationery_format,
                    "layout_side": layout_side,
                    "notes": (notes or "").strip() or None,
                    "actor_id": actor.id,
                    "now": now,
                },
            )
            template_id = int(res.lastrowid)  # type: ignore[arg-type]

            if fields:
                self._replace_fields_in_session(session, template_id, fields)

        self.audit.log_event(
            action="template_created",
            user_id=actor.id,
            entity_type="print_template",
            entity_id=template_id,
            details={
                "template_name": clean_name,
                "template_type": template_type,
                "stationery_format": stationery_format,
                "layout_side": layout_side,
                "version_number": int(next_ver),
                "width_mm": float(width_mm),
                "height_mm": float(height_mm),
            },
        )
        return self.get_template(actor, template_id)

    def save_template_draft(
        self,
        actor: AuthenticatedUser,
        template: PrintTemplateSpec,
    ) -> PrintTemplateSpec:
        """Persist edits to a draft template (metadata + all fields atomically)."""
        actor.require_permission(PERM_TEMPLATES_MANAGE)
        if template.id is None:
            raise TemplateError("Cannot save draft without a template ID.")
        clean_name = (template.template_name or "").strip()
        if not clean_name:
            raise TemplateError("Template name is required.")
        validate_dimensions(template.width_mm, template.height_mm)
        if template.orientation not in VALID_ORIENTATIONS:
            raise TemplateError(f"Invalid orientation: {template.orientation!r}")

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            existing = session.execute(
                text("SELECT status FROM print_templates WHERE id = :id;"),
                {"id": template.id},
            ).fetchone()
            if existing is None:
                raise TemplateError(f"Template #{template.id} not found.")
            if str(existing[0]) != "draft":
                raise TemplateError(
                    f"Only draft templates can be edited in place (current status: {existing[0]}). "
                    "Duplicate it to create a new draft version."
                )

            session.execute(
                text(
                    "UPDATE print_templates SET "
                    "template_name = :template_name, width_mm = :width_mm, height_mm = :height_mm, "
                    "orientation = :orientation, reference_image_path = :ref_path, "
                    "scan_rotation_deg = :scan_rot, "
                    "notes = :notes, updated_by = :actor_id, updated_at = :now "
                    "WHERE id = :id;"
                ),
                {
                    "template_name": clean_name,
                    "width_mm": float(template.width_mm),
                    "height_mm": float(template.height_mm),
                    "orientation": template.orientation,
                    "ref_path": template.reference_image_path,
                    "scan_rot": normalize_rotation(template.scan_rotation_deg),
                    "notes": (template.notes or "").strip() or None,
                    "actor_id": actor.id,
                    "now": now,
                    "id": template.id,
                },
            )
            self._replace_fields_in_session(session, template.id, template.fields)

        self.audit.log_event(
            action="template_updated",
            user_id=actor.id,
            entity_type="print_template",
            entity_id=template.id,
            details={
                "template_name": clean_name,
                "field_count": len(template.fields),
            },
        )
        return self.get_template(actor, template.id)

    def duplicate_template(
        self,
        actor: AuthenticatedUser,
        source_template_id: int,
        *,
        new_name: str | None = None,
    ) -> PrintTemplateSpec:
        """Create a new draft version copying dimensions, scan reference, and fields."""
        actor.require_permission(PERM_TEMPLATES_MANAGE)
        source = self.get_template(actor, source_template_id)
        # Normalize legacy receipt_voucher rows onto shared payment_voucher layout when duplicating.
        target_type = "payment_voucher" if source.template_type == "receipt_voucher" else source.template_type
        target_name = (new_name or f"{source.template_name} (Copy)").strip()
        cloned_fields = [f.clone() for f in source.fields]
        created = self.create_template(
            actor,
            template_name=target_name,
            template_type=target_type,
            width_mm=source.width_mm,
            height_mm=source.height_mm,
            orientation=source.orientation,
            reference_image_path=source.reference_image_path,
            scan_rotation_deg=source.scan_rotation_deg,
            notes=f"Duplicated from v{source.version_number} ({source.template_name})",
            fields=cloned_fields,
        )
        self.audit.log_event(
            action="template_duplicated",
            user_id=actor.id,
            entity_type="print_template",
            entity_id=created.id,
            details={"source_id": source_template_id, "new_version": created.version_number},
        )
        return created

    def approve_template(self, actor: AuthenticatedUser, template_id: int) -> PrintTemplateSpec:
        """Mark a draft template as approved (read-only immutable version)."""
        actor.require_permission(PERM_TEMPLATES_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT status, template_name FROM print_templates WHERE id = :id;"),
                {"id": template_id},
            ).fetchone()
            if row is None:
                raise TemplateError(f"Template #{template_id} not found.")
            if str(row[0]) == "archived":
                raise TemplateError("Archived templates cannot be approved directly. Duplicate first.")
            if str(row[0]) == "approved":
                return self.get_template(actor, template_id)

            session.execute(
                text(
                    "UPDATE print_templates SET status = 'approved', "
                    "approved_at = :now, approved_by = :actor_id, updated_at = :now, updated_by = :actor_id "
                    "WHERE id = :id;"
                ),
                {"now": now, "actor_id": actor.id, "id": template_id},
            )
            name = str(row[1])

        self.audit.log_event(
            action="template_approved",
            user_id=actor.id,
            entity_type="print_template",
            entity_id=template_id,
            details={"template_name": name},
        )
        return self.get_template(actor, template_id)

    def activate_template(self, actor: AuthenticatedUser, template_id: int) -> PrintTemplateSpec:
        """Activate an approved template as the current template for its stationery layout."""
        actor.require_permission(PERM_TEMPLATES_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT template_type, status, template_name FROM print_templates WHERE id = :id;"),
                {"id": template_id},
            ).fetchone()
            if row is None:
                raise TemplateError(f"Template #{template_id} not found.")
            template_type = str(row[0])
            status = str(row[1])
            name = str(row[2])
            if status != "approved":
                raise TemplateError("Only approved templates can be activated.")

            session.execute(
                text(
                    "UPDATE print_templates SET is_active = 0, updated_at = :now, updated_by = :actor_id "
                    "WHERE template_type = :template_type AND id != :id;"
                ),
                {"now": now, "actor_id": actor.id, "template_type": template_type, "id": template_id},
            )
            session.execute(
                text(
                    "UPDATE print_templates SET is_active = 1, updated_at = :now, updated_by = :actor_id "
                    "WHERE id = :id;"
                ),
                {"now": now, "actor_id": actor.id, "id": template_id},
            )

        self.audit.log_event(
            action="template_activated",
            user_id=actor.id,
            entity_type="print_template",
            entity_id=template_id,
            details={"template_type": template_type, "template_name": name},
        )
        return self.get_template(actor, template_id)

    def deactivate_template(self, actor: AuthenticatedUser, template_id: int) -> PrintTemplateSpec:
        """Deactivate an active template without archiving or deleting it."""
        actor.require_permission(PERM_TEMPLATES_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT template_name FROM print_templates WHERE id = :id;"),
                {"id": template_id},
            ).fetchone()
            if row is None:
                raise TemplateError(f"Template #{template_id} not found.")
            name = str(row[0])
            session.execute(
                text(
                    "UPDATE print_templates SET is_active = 0, updated_at = :now, updated_by = :actor_id "
                    "WHERE id = :id;"
                ),
                {"now": now, "actor_id": actor.id, "id": template_id},
            )

        self.audit.log_event(
            action="template_deactivated",
            user_id=actor.id,
            entity_type="print_template",
            entity_id=template_id,
            details={"template_name": name},
        )
        return self.get_template(actor, template_id)

    def archive_template(self, actor: AuthenticatedUser, template_id: int) -> PrintTemplateSpec:
        """Archive a template version (preserves history, clears active flag)."""
        actor.require_permission(PERM_TEMPLATES_MANAGE)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            row = session.execute(
                text("SELECT template_name FROM print_templates WHERE id = :id;"),
                {"id": template_id},
            ).fetchone()
            if row is None:
                raise TemplateError(f"Template #{template_id} not found.")
            name = str(row[0])
            session.execute(
                text(
                    "UPDATE print_templates SET status = 'archived', is_active = 0, "
                    "updated_at = :now, updated_by = :actor_id WHERE id = :id;"
                ),
                {"now": now, "actor_id": actor.id, "id": template_id},
            )

        self.audit.log_event(
            action="template_archived",
            user_id=actor.id,
            entity_type="print_template",
            entity_id=template_id,
            details={"template_name": name},
        )
        return self.get_template(actor, template_id)

    def delete_template(self, actor: AuthenticatedUser, template_id: int) -> bool:
        """Safely delete an inactive, unused template and clean up unreferenced scan files.

        - Requires ``templates.manage`` permission.
        - Active templates MUST be deactivated or replaced before deletion.
        - Templates referenced by ``print_jobs`` cannot be physically deleted (use Archive instead).
        - Deletes the associated scan file only if stored inside ``scans_dir`` and no other
          template references it.
        """
        actor.require_permission(PERM_TEMPLATES_MANAGE)

        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT template_name, template_type, version_number, status, is_active, "
                    "       reference_image_path "
                    "FROM print_templates WHERE id = :id;"
                ),
                {"id": template_id},
            ).fetchone()
            if row is None:
                raise TemplateError(f"Template #{template_id} not found.")

            name = str(row[0])
            t_type = str(row[1])
            version_num = int(row[2])
            status = str(row[3])
            is_active = bool(row[4])
            scan_path_str = str(row[5]) if row[5] is not None else None

            if is_active:
                raise TemplateError(
                    "Active templates cannot be deleted. Deactivate or replace it first."
                )

            job_count = int(
                session.execute(
                    text("SELECT COUNT(*) FROM print_jobs WHERE template_id = :id;"),
                    {"id": template_id},
                ).scalar_one()
            )
            if job_count > 0:
                raise TemplateError(
                    f"Cannot delete '{name}' because it is referenced by {job_count} print history "
                    "record(s). Use Archive instead to preserve historical traceability."
                )

            session.execute(text("DELETE FROM print_templates WHERE id = :id;"), {"id": template_id})

            # Check if any remaining template still references the same scan file.
            other_refs = 0
            if scan_path_str:
                other_refs = int(
                    session.execute(
                        text(
                            "SELECT COUNT(*) FROM print_templates "
                            "WHERE reference_image_path = :path;"
                        ),
                        {"path": scan_path_str},
                    ).scalar_one()
                )

        removed_scan = False
        if scan_path_str and other_refs == 0:
            candidate = Path(scan_path_str)
            try:
                if (
                    candidate.is_file()
                    and self.scans_dir.resolve() in candidate.resolve().parents
                ):
                    candidate.unlink()
                    removed_scan = True
            except OSError as exc:
                logger.warning("Could not delete orphaned scan file %s: %s", candidate, exc)

        self.audit.log_event(
            action="template_deleted",
            user_id=actor.id,
            entity_type="print_template",
            entity_id=template_id,
            details={
                "template_name": name,
                "template_type": t_type,
                "version_number": version_num,
                "previous_status": status,
                "removed_orphaned_scan": removed_scan,
            },
        )
        return True

    def _replace_fields_in_session(
        self, session, template_id: int, fields: list[TemplateFieldSpec]
    ) -> None:
        session.execute(
            text("DELETE FROM template_fields WHERE template_id = :id;"),
            {"id": template_id},
        )
        seen_keys: set[str] = set()
        for idx, f in enumerate(fields):
            key = (f.field_key or "").strip()
            if not key:
                raise TemplateError("Every field must have a non-empty field key.")
            if key in seen_keys:
                raise TemplateError(f"Duplicate field key in template: '{key}'.")
            seen_keys.add(key)

            rotation = normalize_rotation(f.rotation_deg)
            vis_cond = f.visibility_condition if f.visibility_condition in VALID_VISIBILITY_CONDITIONS else "always"

            session.execute(
                text(
                    "INSERT INTO template_fields "
                    "(template_id, field_key, display_label, field_type, x_mm, y_mm, width_mm, height_mm, "
                    " font_family, font_size_pt, is_bold, is_italic, rotation_deg, "
                    " horizontal_alignment, vertical_alignment, wrap_mode, "
                    " line_spacing, max_lines, is_visible, visibility_condition, "
                    " sample_text, format_pattern, z_order) "
                    "VALUES (:template_id, :field_key, :display_label, :field_type, :x_mm, :y_mm, :width_mm, :height_mm, "
                    "        :font_family, :font_size_pt, :is_bold, :is_italic, :rotation_deg, "
                    "        :h_align, :v_align, :wrap_mode, "
                    "        :line_spacing, :max_lines, :is_visible, :visibility_condition, "
                    "        :sample_text, :format_pattern, :z_order);"
                ),
                {
                    "template_id": template_id,
                    "field_key": key,
                    "display_label": (f.display_label or key).strip(),
                    "field_type": f.field_type if f.field_type in ("data", "static_text") else "data",
                    "x_mm": float(f.x_mm),
                    "y_mm": float(f.y_mm),
                    "width_mm": max(0.5, float(f.width_mm)),
                    "height_mm": max(0.5, float(f.height_mm)),
                    "font_family": (f.font_family or "Segoe UI").strip(),
                    "font_size_pt": max(4.0, float(f.font_size_pt)),
                    "is_bold": 1 if f.is_bold else 0,
                    "is_italic": 1 if f.is_italic else 0,
                    "rotation_deg": rotation,
                    "h_align": f.horizontal_alignment,
                    "v_align": f.vertical_alignment,
                    "wrap_mode": f.wrap_mode,
                    "line_spacing": max(0.5, float(f.line_spacing)),
                    "max_lines": int(f.max_lines) if f.max_lines is not None else None,
                    "is_visible": 1 if f.is_visible else 0,
                    "visibility_condition": vis_cond,
                    "sample_text": f.sample_text or "",
                    "format_pattern": f.format_pattern or "",
                    "z_order": int(f.z_order) if f.z_order else idx,
                },
            )

    @staticmethod
    def _row_to_template(row, *, fields: list[TemplateFieldSpec]) -> PrintTemplateSpec:
        return PrintTemplateSpec(
            id=int(row[0]),
            template_type=str(row[1]),
            version_number=int(row[2]),
            template_name=str(row[3]),
            width_mm=float(row[4]),
            height_mm=float(row[5]),
            reference_image_path=str(row[6]) if row[6] is not None else None,
            scan_rotation_deg=int(row[7]) if row[7] is not None else 0,
            orientation=str(row[8]),
            stationery_format=str(row[9]) if row[9] is not None else "shared_voucher",
            layout_side=str(row[10]) if row[10] is not None else "single",
            status=str(row[11]),
            is_active=bool(row[12]),
            notes=str(row[13]) if row[13] is not None else None,
            created_by=int(row[14]) if row[14] is not None else None,
            updated_by=int(row[15]) if row[15] is not None else None,
            approved_by=int(row[16]) if row[16] is not None else None,
            created_at=str(row[17]) if row[17] is not None else None,
            updated_at=str(row[18]) if row[18] is not None else None,
            approved_at=str(row[19]) if row[19] is not None else None,
            fields=fields,
        )

    @staticmethod
    def _row_to_field(row) -> TemplateFieldSpec:
        return TemplateFieldSpec(
            id=int(row[0]),
            field_key=str(row[1]),
            display_label=str(row[2]) if row[2] is not None else str(row[1]),
            field_type=str(row[3]) if row[3] is not None else "data",
            x_mm=float(row[4]),
            y_mm=float(row[5]),
            width_mm=float(row[6]),
            height_mm=float(row[7]),
            font_family=str(row[8]),
            font_size_pt=float(row[9]),
            is_bold=bool(row[10]),
            is_italic=bool(row[11]),
            rotation_deg=int(row[12]) if row[12] is not None else 0,
            horizontal_alignment=str(row[13]),
            vertical_alignment=str(row[14]),
            wrap_mode=str(row[15]),
            line_spacing=float(row[16]),
            max_lines=int(row[17]) if row[17] is not None else None,
            is_visible=bool(row[18]),
            visibility_condition=str(row[19]) if row[19] is not None else "always",
            sample_text=str(row[20]) if row[20] is not None else "",
            format_pattern=str(row[21]) if row[21] is not None else "",
            z_order=int(row[22]) if row[22] is not None else 0,
        )
