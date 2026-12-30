"""Local offline authentication and user/role management service.

Uses Argon2id password hashing and enforces RBAC permissions inside the service layer.
No credentials or passwords are ever hardcoded or logged.
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import text

from app.core.permissions import (
    DEFAULT_ROLE_PERMISSIONS,
    PERM_USERS_MANAGE,
    ROLE_ADMIN,
    ROLE_GUEST,
    ROLE_STAFF,
    VALID_ROLES,
    AuthenticatedUser,
    normalize_permissions,
    role_label,
)
from app.core.security import hash_password, needs_rehash, verify_password
from app.infrastructure.database import DatabaseManager
from app.services.audit_service import AuditService


class AuthenticationError(Exception):
    """Raised when login credentials are invalid or the account is inactive."""


class UserManagementError(ValueError):
    """Raised when user creation, editing, or role changes violate rules."""


@dataclass(frozen=True)
class UserSummary:
    id: int
    username: str
    display_name: str
    role: str
    is_active: bool
    permissions: frozenset[str]
    created_at: str
    updated_at: str | None

    @property
    def role_display(self) -> str:
        return role_label(self.role)


class AuthService:
    """Handles local authentication, initial admin setup, users, and permissions."""

    def __init__(self, db: DatabaseManager, audit: AuditService) -> None:
        self.db = db
        self.audit = audit

    def has_any_users(self) -> bool:
        """Return True if at least one local user account exists."""
        with self.db.session_scope() as session:
            count = session.execute(text("SELECT COUNT(*) FROM users;")).scalar_one()
        return int(count) > 0

    def create_initial_admin(
        self,
        *,
        username: str,
        display_name: str,
        password: str,
    ) -> AuthenticatedUser:
        """Create the first Administrator account during secure first-run setup."""
        if self.has_any_users():
            raise UserManagementError(
                "Initial administrator setup is already complete. Log in to manage users."
            )
        clean_username = self._normalize_username(username)
        clean_display = self._normalize_display_name(display_name)
        pw_hash = hash_password(password)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            result = session.execute(
                text(
                    "INSERT INTO users (username, display_name, password_hash, role, is_active, created_at, updated_at) "
                    "VALUES (:username, :display_name, :password_hash, :role, 1, :now, :now);"
                ),
                {
                    "username": clean_username,
                    "display_name": clean_display,
                    "password_hash": pw_hash,
                    "role": ROLE_ADMIN,
                    "now": now,
                },
            )
            user_id = int(result.lastrowid)  # type: ignore[arg-type]

        self.audit.log_event(
            action="initial_admin_created",
            user_id=user_id,
            entity_type="user",
            entity_id=user_id,
            details={"username": clean_username, "role": ROLE_ADMIN},
        )
        return AuthenticatedUser(
            id=user_id,
            username=clean_username,
            display_name=clean_display,
            role=ROLE_ADMIN,
            permissions=DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN],
        )

    def authenticate(self, username: str, password: str) -> AuthenticatedUser:
        """Verify local username & password offline and return an ``AuthenticatedUser``."""
        clean_username = (username or "").strip().lower()
        if not clean_username or not password:
            self.audit.log_event(
                action="login_failed",
                entity_type="user",
                details={"username": clean_username or "<empty>", "reason": "missing_credentials"},
            )
            raise AuthenticationError("Please enter both username and password.")

        with self.db.session_scope() as session:
            row = session.execute(
                text(
                    "SELECT id, username, display_name, password_hash, role, is_active "
                    "FROM users WHERE LOWER(username) = :username;"
                ),
                {"username": clean_username},
            ).fetchone()

        if row is None:
            self.audit.log_event(
                action="login_failed",
                entity_type="user",
                details={"username": clean_username, "reason": "unknown_user"},
            )
            raise AuthenticationError("Invalid username or password.")

        user_id = int(row[0])
        db_username = str(row[1])
        display_name = str(row[2])
        pw_hash = str(row[3])
        role = str(row[4])
        is_active = bool(row[5])

        if not is_active:
            self.audit.log_event(
                action="login_failed",
                user_id=user_id,
                entity_type="user",
                entity_id=user_id,
                details={"username": db_username, "reason": "account_inactive"},
            )
            raise AuthenticationError("This account has been deactivated. Contact an administrator.")

        if not verify_password(pw_hash, password):
            self.audit.log_event(
                action="login_failed",
                user_id=user_id,
                entity_type="user",
                entity_id=user_id,
                details={"username": db_username, "reason": "invalid_password"},
            )
            raise AuthenticationError("Invalid username or password.")

        # Transparently upgrade Argon2 parameters if needed.
        if needs_rehash(pw_hash):
            new_hash = hash_password(password)
            with self.db.session_scope() as session:
                session.execute(
                    text("UPDATE users SET password_hash = :pw_hash, updated_at = :now WHERE id = :id;"),
                    {
                        "pw_hash": new_hash,
                        "now": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                        "id": user_id,
                    },
                )

        permissions = self._resolve_permissions(user_id, role)
        self.audit.log_event(
            action="login_success",
            user_id=user_id,
            entity_type="user",
            entity_id=user_id,
            details={"username": db_username, "role": role},
        )
        return AuthenticatedUser(
            id=user_id,
            username=db_username,
            display_name=display_name,
            role=role,
            permissions=permissions,
        )

    def logout(self, user: AuthenticatedUser | None) -> None:
        """Record logout event in the audit log."""
        if user is not None:
            self.audit.log_event(
                action="logout",
                user_id=user.id,
                entity_type="user",
                entity_id=user.id,
                details={"username": user.username},
            )

    def list_users(self, actor: AuthenticatedUser) -> list[UserSummary]:
        """List all local user accounts (requires ``users.manage``)."""
        actor.require_permission(PERM_USERS_MANAGE)
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT id, username, display_name, role, is_active, created_at, updated_at "
                    "FROM users ORDER BY id ASC;"
                )
            ).fetchall()
        result: list[UserSummary] = []
        for r in rows:
            uid = int(r[0])
            role = str(r[3])
            result.append(
                UserSummary(
                    id=uid,
                    username=str(r[1]),
                    display_name=str(r[2]),
                    role=role,
                    is_active=bool(r[4]),
                    permissions=self._resolve_permissions(uid, role),
                    created_at=str(r[5]),
                    updated_at=str(r[6]) if r[6] is not None else None,
                )
            )
        return result

    def create_user(
        self,
        actor: AuthenticatedUser,
        *,
        username: str,
        display_name: str,
        password: str,
        role: str,
        permissions: Iterable[str] | None = None,
    ) -> UserSummary:
        """Create a new local account (requires ``users.manage``)."""
        actor.require_permission(PERM_USERS_MANAGE)
        clean_username = self._normalize_username(username)
        clean_display = self._normalize_display_name(display_name)
        if role not in VALID_ROLES:
            raise UserManagementError(f"Invalid role: {role!r}")

        pw_hash = hash_password(password)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        effective_perms = self._permissions_for_role(role, permissions)

        try:
            with self.db.session_scope() as session:
                res = session.execute(
                    text(
                        "INSERT INTO users (username, display_name, password_hash, role, is_active, created_at, updated_at) "
                        "VALUES (:username, :display_name, :password_hash, :role, 1, :now, :now);"
                    ),
                    {
                        "username": clean_username,
                        "display_name": clean_display,
                        "password_hash": pw_hash,
                        "role": role,
                        "now": now,
                    },
                )
                user_id = int(res.lastrowid)  # type: ignore[arg-type]
                if role == ROLE_STAFF:
                    self._save_permissions_in_session(session, user_id, effective_perms)
        except Exception as exc:
            if "UNIQUE constraint failed" in str(exc):
                raise UserManagementError(f"Username '{clean_username}' already exists.") from exc
            raise

        self.audit.log_event(
            action="user_created",
            user_id=actor.id,
            entity_type="user",
            entity_id=user_id,
            details={
                "username": clean_username,
                "role": role,
                "permissions": sorted(effective_perms),
            },
        )
        return UserSummary(
            id=user_id,
            username=clean_username,
            display_name=clean_display,
            role=role,
            is_active=True,
            permissions=effective_perms,
            created_at=now,
            updated_at=now,
        )

    def update_user(
        self,
        actor: AuthenticatedUser,
        *,
        user_id: int,
        display_name: str,
        role: str,
        is_active: bool,
        permissions: Iterable[str] | None = None,
    ) -> None:
        """Update display name, role, active state, and Staff permissions."""
        actor.require_permission(PERM_USERS_MANAGE)
        if role not in VALID_ROLES:
            raise UserManagementError(f"Invalid role: {role!r}")
        clean_display = self._normalize_display_name(display_name)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            target = session.execute(
                text("SELECT username, role, is_active FROM users WHERE id = :id;"),
                {"id": user_id},
            ).fetchone()
            if target is None:
                raise UserManagementError("User not found.")

            target_username = str(target[0])
            old_role = str(target[1])
            old_active = bool(target[2])

            # Prevent removing or deactivating the last active Administrator.
            if old_role == ROLE_ADMIN and old_active and (role != ROLE_ADMIN or not is_active):
                active_admins = session.execute(
                    text(
                        "SELECT COUNT(*) FROM users "
                        "WHERE role = :role AND is_active = 1 AND id != :id;"
                    ),
                    {"role": ROLE_ADMIN, "id": user_id},
                ).scalar_one()
                if int(active_admins) == 0:
                    raise UserManagementError(
                        "Cannot deactivate or demote the last active Administrator account."
                    )

            session.execute(
                text(
                    "UPDATE users SET display_name = :display_name, role = :role, "
                    "is_active = :is_active, updated_at = :now WHERE id = :id;"
                ),
                {
                    "display_name": clean_display,
                    "role": role,
                    "is_active": 1 if is_active else 0,
                    "now": now,
                    "id": user_id,
                },
            )

            if role == ROLE_STAFF:
                effective_perms = self._permissions_for_role(role, permissions)
                self._save_permissions_in_session(session, user_id, effective_perms)
            else:
                session.execute(
                    text("DELETE FROM user_permissions WHERE user_id = :id;"),
                    {"id": user_id},
                )
                effective_perms = DEFAULT_ROLE_PERMISSIONS[role]

        self.audit.log_event(
            action="user_permissions_updated",
            user_id=actor.id,
            entity_type="user",
            entity_id=user_id,
            details={
                "username": target_username,
                "old_role": old_role,
                "new_role": role,
                "is_active": is_active,
                "permissions": sorted(effective_perms),
            },
        )

    def reset_password(
        self,
        actor: AuthenticatedUser,
        *,
        user_id: int,
        new_password: str,
    ) -> None:
        """Reset a user's password (requires ``users.manage``)."""
        actor.require_permission(PERM_USERS_MANAGE)
        pw_hash = hash_password(new_password)
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")

        with self.db.session_scope() as session:
            target = session.execute(
                text("SELECT username FROM users WHERE id = :id;"),
                {"id": user_id},
            ).fetchone()
            if target is None:
                raise UserManagementError("User not found.")
            target_username = str(target[0])
            session.execute(
                text("UPDATE users SET password_hash = :pw_hash, updated_at = :now WHERE id = :id;"),
                {"pw_hash": pw_hash, "now": now, "id": user_id},
            )

        self.audit.log_event(
            action="user_password_reset",
            user_id=actor.id,
            entity_type="user",
            entity_id=user_id,
            details={"username": target_username},
        )

    def _resolve_permissions(self, user_id: int, role: str) -> frozenset[str]:
        if role == ROLE_ADMIN:
            return DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]
        if role == ROLE_GUEST:
            return DEFAULT_ROLE_PERMISSIONS[ROLE_GUEST]
        with self.db.session_scope() as session:
            rows = session.execute(
                text("SELECT permission_key FROM user_permissions WHERE user_id = :id;"),
                {"id": user_id},
            ).fetchall()
        if not rows:
            return DEFAULT_ROLE_PERMISSIONS[ROLE_STAFF]
        return normalize_permissions(str(r[0]) for r in rows)

    def _permissions_for_role(
        self, role: str, requested: Iterable[str] | None
    ) -> frozenset[str]:
        if role == ROLE_ADMIN:
            return DEFAULT_ROLE_PERMISSIONS[ROLE_ADMIN]
        if role == ROLE_GUEST:
            return DEFAULT_ROLE_PERMISSIONS[ROLE_GUEST]
        if requested is None:
            return DEFAULT_ROLE_PERMISSIONS[ROLE_STAFF]
        return normalize_permissions(requested)

    def _save_permissions_in_session(
        self, session, user_id: int, permissions: frozenset[str]
    ) -> None:
        session.execute(
            text("DELETE FROM user_permissions WHERE user_id = :id;"),
            {"id": user_id},
        )
        for perm in sorted(permissions):
            session.execute(
                text(
                    "INSERT INTO user_permissions (user_id, permission_key) "
                    "VALUES (:user_id, :permission_key);"
                ),
                {"user_id": user_id, "permission_key": perm},
            )

    @staticmethod
    def _normalize_username(username: str) -> str:
        clean = (username or "").strip()
        if len(clean) < 3:
            raise UserManagementError("Username must be at least 3 characters long.")
        if any(ch.isspace() for ch in clean):
            raise UserManagementError("Username cannot contain spaces.")
        return clean

    @staticmethod
    def _normalize_display_name(display_name: str) -> str:
        clean = (display_name or "").strip()
        if not clean:
            raise UserManagementError("Display name is required.")
        return clean
