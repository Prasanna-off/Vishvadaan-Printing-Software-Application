"""Print safety, job logging, test/production gates, and history service (Phase 4)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.permissions import PERM_PRINT_EXECUTE, PERM_TEMPLATES_VIEW, AuthenticatedUser
from app.domain.templates import PrintTemplateSpec, is_category_compatible_with_template
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService


class PrintSafetyError(ValueError):
    """Raised when a print request violates production safety rules."""


@dataclass(frozen=True)
class PrintJobRecord:
    id: int
    document_type: str
    document_id: int
    document_category: str | None
    template_id: int | None
    template_version: int | None
    printer_profile_id: int | None
    printer_name: str | None
    print_mode: str
    copy_count: int
    is_reprint: bool
    reprint_reason: str | None
    outcome: str
    status_note: str | None
    operator_name: str | None
    submitted_at: str


class PrintService:
    """Enforces production print safety and logs print/reprint jobs without false success claims."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    def validate_production_print(
        self,
        actor: AuthenticatedUser,
        template: PrintTemplateSpec,
        *,
        document_category: str | None = None,
        is_reprint: bool = False,
        reprint_reason: str | None = None,
    ) -> None:
        """Strictly gate production printing on approved + active templates, compatibility, and reprint reasons."""
        actor.require_permission(PERM_PRINT_EXECUTE)
        if document_category and not is_category_compatible_with_template(document_category, template.template_type):
            raise PrintSafetyError(
                f"Category mismatch: '{document_category}' cannot be printed using "
                f"'{template.type_display}' template '{template.template_name}'."
            )
        if template.status != "approved":
            raise PrintSafetyError(
                f"Production print blocked: '{template.template_name}' is '{template.status}'. "
                "Only approved templates may be used for production printing."
            )
        if not template.is_active:
            raise PrintSafetyError(
                f"Production print blocked: '{template.template_name}' (v{template.version_number}) "
                "is not the active template."
            )
        if is_reprint and not (reprint_reason or "").strip():
            raise PrintSafetyError("Reprinting requires an explicit reason.")

    def record_print_job(
        self,
        actor: AuthenticatedUser,
        *,
        document_type: str,
        document_id: int,
        document_category: str | None,
        template: PrintTemplateSpec | None,
        printer_profile_id: int | None,
        printer_name: str | None,
        print_mode: str,  # 'test' | 'production' | 'reprint'
        outcome: str = "submitted",
        is_reprint: bool = False,
        reprint_reason: str | None = None,
        status_note: str | None = None,
    ) -> PrintJobRecord:
        """Record a print job submission. Never claims physical success automatically."""
        if print_mode == "production" and template is not None:
            self.validate_production_print(
                actor,
                template,
                document_category=document_category,
                is_reprint=is_reprint,
                reprint_reason=reprint_reason,
            )

        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        # Test prints use document_id=0 and never consume financial numbers.
        safe_doc_id = 0 if print_mode == "test" else int(document_id)

        with self.db.session_scope() as session:
            res = session.execute(
                text(
                    "INSERT INTO print_jobs "
                    "(document_type, document_id, document_category, template_id, template_version, "
                    " printer_profile_id, printer_name, print_mode, copy_count, is_reprint, "
                    " reprint_reason, submitted_at, outcome, status_note, operator_id) "
                    "VALUES (:dtype, :did, :dcat, :tid, :tver, :pid, :pname, :mode, 1, "
                    "        :is_reprint, :reason, :now, :outcome, :note, :uid);"
                ),
                {
                    "dtype": document_type,
                    "did": safe_doc_id,
                    "dcat": document_category,
                    "tid": template.id if template else None,
                    "tver": template.version_number if template else None,
                    "pid": printer_profile_id,
                    "pname": printer_name,
                    "mode": print_mode,
                    "is_reprint": 1 if is_reprint else 0,
                    "reason": (reprint_reason or "").strip() or None,
                    "now": now,
                    "outcome": outcome,
                    "note": status_note,
                    "uid": actor.id,
                },
            )
            job_id = int(res.lastrowid)  # type: ignore[arg-type]

        self.audit.log_event(
            action="print_job_recorded",
            user_id=actor.id,
            entity_type="print_job",
            entity_id=job_id,
            details={
                "mode": print_mode,
                "document_type": document_type,
                "document_category": document_category,
                "outcome": outcome,
                "is_reprint": is_reprint,
                "template_id": template.id if template else None,
            },
        )
        return self.list_print_history(actor, limit=1)[0]

    def list_print_history(
        self,
        actor: AuthenticatedUser,
        *,
        limit: int = 200,
    ) -> list[PrintJobRecord]:
        actor.require_permission(PERM_TEMPLATES_VIEW)
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT j.id, j.document_type, j.document_id, j.document_category, "
                    "       j.template_id, j.template_version, j.printer_profile_id, j.printer_name, "
                    "       j.print_mode, j.copy_count, j.is_reprint, j.reprint_reason, "
                    "       j.outcome, j.status_note, u.username, j.submitted_at "
                    "FROM print_jobs j "
                    "LEFT JOIN users u ON u.id = j.operator_id "
                    "ORDER BY j.id DESC LIMIT :limit;"
                ),
                {"limit": max(1, min(int(limit), 500))},
            ).fetchall()
        return [
            PrintJobRecord(
                id=int(r[0]),
                document_type=str(r[1]),
                document_id=int(r[2]),
                document_category=str(r[3]) if r[3] else None,
                template_id=int(r[4]) if r[4] is not None else None,
                template_version=int(r[5]) if r[5] is not None else None,
                printer_profile_id=int(r[6]) if r[6] is not None else None,
                printer_name=str(r[7]) if r[7] else None,
                print_mode=str(r[8]),
                copy_count=int(r[9]),
                is_reprint=bool(r[10]),
                reprint_reason=str(r[11]) if r[11] else None,
                outcome=str(r[12]),
                status_note=str(r[13]) if r[13] else None,
                operator_name=str(r[14]) if r[14] else None,
                submitted_at=str(r[15]),
            )
            for r in rows
        ]
