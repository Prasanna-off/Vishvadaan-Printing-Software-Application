"""Audit logging service for security and administrative events.

Never records passwords, password hashes, tokens, or other secrets.
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import text

from app.core.permissions import PERM_AUDIT_VIEW, AuthenticatedUser
from app.infrastructure.database import DatabaseManager

logger = logging.getLogger("vishvadaan.audit")

_BLOCKED_KEYS = frozenset(
    {"password", "new_password", "current_password", "password_hash", "secret", "token"}
)


def _sanitize_details(details: str | dict[str, Any] | None) -> str | None:
    if details is None:
        return None
    if isinstance(details, dict):
        cleaned = {
            k: "[REDACTED]" if k.lower() in _BLOCKED_KEYS else v
            for k, v in details.items()
        }
        return json.dumps(cleaned, ensure_ascii=False, sort_keys=True)
    return str(details)


@dataclass(frozen=True)
class AuditLogEntry:
    id: int
    user_id: int | None
    username: str | None
    action: str
    entity_type: str | None
    entity_id: int | None
    details: str | None
    created_at: str


class AuditService:
    """Writes and queries immutable security/administrative audit entries."""

    def __init__(self, db: DatabaseManager) -> None:
        self.db = db

    def log_event(
        self,
        *,
        action: str,
        user_id: int | None = None,
        entity_type: str | None = None,
        entity_id: int | None = None,
        details: str | dict[str, Any] | None = None,
    ) -> None:
        """Persist an audit log row."""
        sanitized = _sanitize_details(details)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            session.execute(
                text(
                    "INSERT INTO audit_logs (user_id, action, entity_type, entity_id, details, created_at) "
                    "VALUES (:user_id, :action, :entity_type, :entity_id, :details, :created_at);"
                ),
                {
                    "user_id": user_id,
                    "action": action,
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "details": sanitized,
                    "created_at": now,
                },
            )
        logger.info("Audit event: action=%s entity=%s:%s user_id=%s", action, entity_type, entity_id, user_id)

    def list_audit_logs(self, actor: AuthenticatedUser, *, limit: int = 200) -> list[AuditLogEntry]:
        """Return most recent audit log entries (requires ``audit.view`` permission)."""
        actor.require_permission(PERM_AUDIT_VIEW)
        safe_limit = max(1, min(int(limit), 1000))
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT a.id, a.user_id, u.username, a.action, a.entity_type, "
                    "       a.entity_id, a.details, a.created_at "
                    "FROM audit_logs a "
                    "LEFT JOIN users u ON u.id = a.user_id "
                    "ORDER BY a.id DESC "
                    "LIMIT :limit;"
                ),
                {"limit": safe_limit},
            ).fetchall()
        return [
            AuditLogEntry(
                id=int(r[0]),
                user_id=int(r[1]) if r[1] is not None else None,
                username=str(r[2]) if r[2] is not None else None,
                action=str(r[3]),
                entity_type=str(r[4]) if r[4] is not None else None,
                entity_id=int(r[5]) if r[5] is not None else None,
                details=str(r[6]) if r[6] is not None else None,
                created_at=str(r[7]),
            )
            for r in rows
        ]
