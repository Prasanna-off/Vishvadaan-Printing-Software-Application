"""Role-based access control (RBAC) definitions and permission checks.

Database role codes remain aligned with baseline schema.sql CHECK constraint:
- 'admin'    -> Administrator (Full access)
- 'operator' -> Staff (Configurable assigned permissions)
- 'viewer'   -> Guest (Read-only access)
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass

ROLE_ADMIN = "admin"
ROLE_STAFF = "operator"
ROLE_GUEST = "viewer"

VALID_ROLES: tuple[str, ...] = (ROLE_ADMIN, ROLE_STAFF, ROLE_GUEST)

ROLE_LABELS: dict[str, str] = {
    ROLE_ADMIN: "Administrator",
    ROLE_STAFF: "Staff",
    ROLE_GUEST: "Guest",
}


def role_label(role: str) -> str:
    return ROLE_LABELS.get(role, role)


# Permission keys enforced in the service layer (not only hidden in UI).
PERM_SETTINGS_VIEW = "settings.view"
PERM_SETTINGS_MANAGE = "settings.manage"
PERM_USERS_MANAGE = "users.manage"
PERM_BACKUP_VIEW = "backup.view"
PERM_BACKUP_CREATE = "backup.create"
PERM_BACKUP_RESTORE = "backup.restore"
PERM_AUDIT_VIEW = "audit.view"
PERM_DATA_READ = "data.read"
PERM_DATA_WRITE = "data.write"
PERM_DONATIONS_DELETE = "donations.delete"
PERM_CHEQUES_DELETE = "cheques.delete"
PERM_VOUCHERS_DELETE = "vouchers.delete"
PERM_PRINT_EXECUTE = "print.execute"
PERM_TEMPLATES_VIEW = "templates.view"
PERM_TEMPLATES_MANAGE = "templates.manage"
PERM_PRINTERS_MANAGE = "printers.manage"
PERM_CALIBRATION_APPROVE = "calibration.approve"

ALL_PERMISSIONS: tuple[tuple[str, str], ...] = (
    (PERM_DATA_READ, "View transactions & reports (read-only)"),
    (PERM_DATA_WRITE, "Create & edit transactions (future modules)"),
    (PERM_DONATIONS_DELETE, "Permanently delete unprinted, unlinked donations (Admin)"),
    (PERM_CHEQUES_DELETE, "Permanently delete unprinted, unlinked cheques (Admin)"),
    (PERM_VOUCHERS_DELETE, "Permanently delete unprinted, unlinked vouchers (Admin)"),
    (PERM_PRINT_EXECUTE, "Print documents & receipts (future modules)"),
    (PERM_TEMPLATES_VIEW, "View stationery templates"),
    (PERM_TEMPLATES_MANAGE, "Design, edit, approve, activate & delete templates"),
    (PERM_PRINTERS_MANAGE, "Manage printer profiles & offsets"),
    (PERM_CALIBRATION_APPROVE, "Approve printer & template calibration"),
    (PERM_SETTINGS_VIEW, "View application settings"),
    (PERM_SETTINGS_MANAGE, "Modify application & organisation settings"),
    (PERM_USERS_MANAGE, "Manage user accounts & permissions"),
    (PERM_BACKUP_VIEW, "View backup history"),
    (PERM_BACKUP_CREATE, "Create manual database backups"),
    (PERM_BACKUP_RESTORE, "Restore database from backup"),
    (PERM_AUDIT_VIEW, "View security & administrative audit log"),
)

PERMISSION_KEYS: frozenset[str] = frozenset(k for k, _ in ALL_PERMISSIONS)

DEFAULT_ROLE_PERMISSIONS: dict[str, frozenset[str]] = {
    ROLE_ADMIN: PERMISSION_KEYS,
    ROLE_STAFF: frozenset(
        {
            PERM_DATA_READ,
            PERM_DATA_WRITE,
            PERM_PRINT_EXECUTE,
            PERM_TEMPLATES_VIEW,
            PERM_SETTINGS_VIEW,
            PERM_BACKUP_VIEW,
            PERM_BACKUP_CREATE,
        }
    ),
    ROLE_GUEST: frozenset(
        {
            PERM_DATA_READ,
            PERM_TEMPLATES_VIEW,
            PERM_SETTINGS_VIEW,
            PERM_BACKUP_VIEW,
        }
    ),
}


class PermissionDeniedError(PermissionError):
    """Raised by services when an authenticated actor lacks a required permission."""

    def __init__(self, permission: str, message: str | None = None) -> None:
        self.permission = permission
        super().__init__(message or f"Permission denied: '{permission}' is required.")


@dataclass(frozen=True)
class AuthenticatedUser:
    """Immutable identity snapshot for the currently logged-in local user."""

    id: int
    username: str
    display_name: str
    role: str
    permissions: frozenset[str]

    @property
    def role_display(self) -> str:
        return role_label(self.role)

    def has_permission(self, permission: str) -> bool:
        if self.role == ROLE_ADMIN:
            return True
        return permission in self.permissions

    def require_permission(self, permission: str) -> None:
        if not self.has_permission(permission):
            raise PermissionDeniedError(permission)


def normalize_permissions(permissions: Iterable[str]) -> frozenset[str]:
    """Keep only known permission keys."""
    return frozenset(p for p in permissions if p in PERMISSION_KEYS)
