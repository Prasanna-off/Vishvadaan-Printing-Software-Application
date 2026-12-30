"""Consistent SQLite backup, integrity verification, and safe restore service.

Guarantees:
- Uses SQLite's online backup API for WAL-safe consistent snapshots.
- Validates integrity and required tables BEFORE restoring.
- Always creates a pre-restore safety backup of the live database before overwriting.
- Records backup/restore history and audit events.
"""

from __future__ import annotations

import hashlib
import logging
import shutil
import sqlite3
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from sqlalchemy import text

from app.core.permissions import (
    PERM_BACKUP_CREATE,
    PERM_BACKUP_RESTORE,
    PERM_BACKUP_VIEW,
    AuthenticatedUser,
)
from app.infrastructure.database import DatabaseManager
from app.infrastructure.migrations import run_migrations
from app.services.audit_service import AuditService
from app.services.settings_service import SettingsService

logger = logging.getLogger("vishvadaan.backup")

REQUIRED_BACKUP_TABLES: tuple[str, ...] = ("schema_version", "users", "app_settings")


class BackupError(RuntimeError):
    """Raised when a backup or restore operation fails safely."""


@dataclass(frozen=True)
class BackupValidationResult:
    is_valid: bool
    message: str
    schema_version: int = 0
    sha256_hash: str = ""
    size_bytes: int = 0


@dataclass(frozen=True)
class BackupRecord:
    id: int
    file_path: str
    file_name: str
    size_bytes: int
    sha256_hash: str | None
    backup_type: str
    status: str
    notes: str | None
    created_by: int | None
    created_by_name: str | None
    created_at: str


def _compute_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return digest.hexdigest()


class BackupService:
    """Manages local database backups, validation, history, and safe restore."""

    def __init__(
        self,
        db: DatabaseManager,
        settings: SettingsService,
        audit: AuditService,
    ) -> None:
        self.db = db
        self.settings = settings
        self.audit = audit

    def resolve_backup_dir(self, override_dir: Path | None = None) -> Path:
        if override_dir is not None:
            return Path(override_dir).resolve()
        current = self.settings.load_settings()
        return Path(current.backup_dir).resolve()

    def create_backup(
        self,
        actor: AuthenticatedUser,
        *,
        destination_dir: Path | None = None,
        backup_type: str = "manual",
        notes: str | None = None,
    ) -> BackupRecord:
        """Create a verified local SQLite snapshot (requires ``backup.create``)."""
        if backup_type == "pre_restore_safety":
            actor.require_permission(PERM_BACKUP_RESTORE)
        else:
            actor.require_permission(PERM_BACKUP_CREATE)

        target_dir = self.resolve_backup_dir(destination_dir)
        timestamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S_%f")
        prefix = "vishvadaan_safety" if backup_type == "pre_restore_safety" else "vishvadaan_backup"
        file_name = f"{prefix}_{timestamp}.db"
        target_path = target_dir / file_name

        try:
            target_dir.mkdir(parents=True, exist_ok=True)
            self._sqlite_online_backup(self.db.db_path, target_path)

            validation = self.validate_backup(target_path)
            if not validation.is_valid:
                target_path.unlink(missing_ok=True)
                raise BackupError(f"Backup failed integrity check: {validation.message}")

            record = self._record_history(
                file_path=str(target_path),
                file_name=file_name,
                size_bytes=validation.size_bytes,
                sha256_hash=validation.sha256_hash,
                backup_type=backup_type,
                status="verified",
                notes=notes,
                created_by=actor.id,
            )
            self.audit.log_event(
                action="backup_created",
                user_id=actor.id,
                entity_type="backup",
                entity_id=record.id,
                details={
                    "file_name": file_name,
                    "backup_type": backup_type,
                    "size_bytes": validation.size_bytes,
                    "sha256": validation.sha256_hash[:16],
                },
            )
            return record
        except Exception as exc:
            logger.exception("Backup creation failed: %s", exc)
            self.audit.log_event(
                action="backup_failed",
                user_id=actor.id,
                entity_type="backup",
                details={"file_name": file_name, "error": str(exc)},
            )
            raise BackupError(f"Failed to create backup: {exc}") from exc

    def validate_backup(
        self,
        backup_path: Path,
        *,
        expected_sha256: str | None = None,
    ) -> BackupValidationResult:
        """Verify that a backup file is a readable, intact Vishvadaan SQLite database."""
        path = Path(backup_path)
        if not path.is_file():
            return BackupValidationResult(False, f"Backup file not found: {path}")

        size_bytes = path.stat().st_size
        if size_bytes == 0:
            return BackupValidationResult(False, "Backup file is empty (0 bytes).")

        sha256_hash = _compute_sha256(path)
        if expected_sha256 and sha256_hash.lower() != expected_sha256.lower():
            return BackupValidationResult(
                False,
                "Backup checksum mismatch — file may have been modified or corrupted.",
                sha256_hash=sha256_hash,
                size_bytes=size_bytes,
            )

        conn: sqlite3.Connection | None = None
        try:
            conn = sqlite3.connect(f"file:{path.resolve().as_posix()}?mode=ro", uri=True)
            integrity = conn.execute("PRAGMA integrity_check;").fetchone()
            if not integrity or str(integrity[0]).lower() != "ok":
                return BackupValidationResult(
                    False,
                    f"SQLite integrity check failed: {integrity[0] if integrity else 'unknown'}",
                    sha256_hash=sha256_hash,
                    size_bytes=size_bytes,
                )

            fk_violations = conn.execute("PRAGMA foreign_key_check;").fetchall()
            if fk_violations:
                return BackupValidationResult(
                    False,
                    f"SQLite foreign key check failed ({len(fk_violations)} violation(s)).",
                    sha256_hash=sha256_hash,
                    size_bytes=size_bytes,
                )

            tables = {
                str(r[0])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%';"
                ).fetchall()
            }
            missing = [t for t in REQUIRED_BACKUP_TABLES if t not in tables]
            if missing:
                return BackupValidationResult(
                    False,
                    f"Backup is missing required tables: {', '.join(missing)}.",
                    sha256_hash=sha256_hash,
                    size_bytes=size_bytes,
                )

            version_row = conn.execute(
                "SELECT COALESCE(MAX(version), 0) FROM schema_version;"
            ).fetchone()
            schema_version = int(version_row[0]) if version_row else 0
            return BackupValidationResult(
                is_valid=True,
                message=f"Integrity OK (schema v{schema_version}, {size_bytes:,} bytes).",
                schema_version=schema_version,
                sha256_hash=sha256_hash,
                size_bytes=size_bytes,
            )
        except sqlite3.DatabaseError as exc:
            return BackupValidationResult(
                False,
                f"Not a valid SQLite database: {exc}",
                sha256_hash=sha256_hash,
                size_bytes=size_bytes,
            )
        finally:
            if conn is not None:
                conn.close()

    def restore_backup(
        self,
        actor: AuthenticatedUser,
        backup_path: Path,
        *,
        expected_sha256: str | None = None,
    ) -> BackupRecord:
        """Safely restore a validated backup after creating a mandatory safety backup.

        Requires ``backup.restore`` permission.
        """
        actor.require_permission(PERM_BACKUP_RESTORE)
        source = Path(backup_path).resolve()

        validation = self.validate_backup(source, expected_sha256=expected_sha256)
        if not validation.is_valid:
            self.audit.log_event(
                action="restore_failed",
                user_id=actor.id,
                entity_type="backup",
                details={"source": str(source), "reason": validation.message},
            )
            raise BackupError(f"Restore aborted — backup validation failed: {validation.message}")

        # Always create a safety backup of the current live database first.
        safety_record = self.create_backup(
            actor,
            backup_type="pre_restore_safety",
            notes=f"Automatic safety backup before restoring {source.name}",
        )
        safety_path = Path(safety_record.file_path)

        live_path = self.db.db_path
        temp_restore = live_path.with_suffix(".restore_tmp")

        try:
            # Stage a clean copy first so any I/O failure never leaves a partial live DB.
            shutil.copy2(source, temp_restore)
            temp_check = self.validate_backup(temp_restore)
            if not temp_check.is_valid:
                temp_restore.unlink(missing_ok=True)
                raise BackupError(f"Staged restore copy failed validation: {temp_check.message}")

            # Release SQLAlchemy pooled handles before replacing the SQLite file.
            self.db.dispose()
            for suffix in ("-wal", "-shm"):
                sidecar = Path(f"{live_path}{suffix}")
                if sidecar.exists():
                    sidecar.unlink()

            temp_restore.replace(live_path)

            # Ensure restored database is migrated up to the current app schema.
            run_migrations(self.db.engine)

            self.audit.log_event(
                action="backup_restored",
                user_id=actor.id,
                entity_type="backup",
                details={
                    "restored_from": source.name,
                    "safety_backup": safety_record.file_name,
                },
            )
            return safety_record
        except Exception as exc:
            logger.exception("Restore failed; attempting rollback from safety backup: %s", exc)
            temp_restore.unlink(missing_ok=True)
            if safety_path.is_file():
                try:
                    self.db.dispose()
                    for suffix in ("-wal", "-shm"):
                        sidecar = Path(f"{live_path}{suffix}")
                        if sidecar.exists():
                            sidecar.unlink()
                    shutil.copy2(safety_path, live_path)
                except Exception:
                    logger.exception("Failed to roll back live DB from safety backup.")
            self.audit.log_event(
                action="restore_failed",
                user_id=actor.id,
                entity_type="backup",
                details={"source": source.name, "error": str(exc)},
            )
            raise BackupError(
                f"Restore failed and the previous database was preserved: {exc}"
            ) from exc

    def list_backup_history(self, actor: AuthenticatedUser, *, limit: int = 100) -> list[BackupRecord]:
        """Return backup history rows (requires ``backup.view`` permission)."""
        actor.require_permission(PERM_BACKUP_VIEW)
        safe_limit = max(1, min(int(limit), 500))
        with self.db.session_scope() as session:
            rows = session.execute(
                text(
                    "SELECT b.id, b.file_path, b.file_name, b.size_bytes, b.sha256_hash, "
                    "       b.backup_type, b.status, b.notes, b.created_by, u.username, b.created_at "
                    "FROM backup_history b "
                    "LEFT JOIN users u ON u.id = b.created_by "
                    "ORDER BY b.id DESC "
                    "LIMIT :limit;"
                ),
                {"limit": safe_limit},
            ).fetchall()
        return [
            BackupRecord(
                id=int(r[0]),
                file_path=str(r[1]),
                file_name=str(r[2]),
                size_bytes=int(r[3]),
                sha256_hash=str(r[4]) if r[4] is not None else None,
                backup_type=str(r[5]),
                status=str(r[6]),
                notes=str(r[7]) if r[7] is not None else None,
                created_by=int(r[8]) if r[8] is not None else None,
                created_by_name=str(r[9]) if r[9] is not None else None,
                created_at=str(r[10]),
            )
            for r in rows
        ]

    def _record_history(
        self,
        *,
        file_path: str,
        file_name: str,
        size_bytes: int,
        sha256_hash: str,
        backup_type: str,
        status: str,
        notes: str | None,
        created_by: int,
    ) -> BackupRecord:
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        with self.db.session_scope() as session:
            res = session.execute(
                text(
                    "INSERT INTO backup_history "
                    "(file_path, file_name, size_bytes, sha256_hash, backup_type, status, notes, created_by, created_at) "
                    "VALUES (:file_path, :file_name, :size_bytes, :sha256_hash, :backup_type, :status, :notes, :created_by, :created_at);"
                ),
                {
                    "file_path": file_path,
                    "file_name": file_name,
                    "size_bytes": size_bytes,
                    "sha256_hash": sha256_hash,
                    "backup_type": backup_type,
                    "status": status,
                    "notes": notes,
                    "created_by": created_by,
                    "created_at": now,
                },
            )
            record_id = int(res.lastrowid)  # type: ignore[arg-type]
        return BackupRecord(
            id=record_id,
            file_path=file_path,
            file_name=file_name,
            size_bytes=size_bytes,
            sha256_hash=sha256_hash,
            backup_type=backup_type,
            status=status,
            notes=notes,
            created_by=created_by,
            created_by_name=None,
            created_at=now,
        )

    def create_automatic_backup(
        self,
        *,
        backup_type: str = "automatic",
        retention_count: int = 14,
    ) -> BackupRecord:
        """Create a verified timestamped automatic/exit backup with retention."""
        target_dir = self.resolve_backup_dir()
        target_dir.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = target_dir / f"vishvadaan_{backup_type}_{stamp}.sqlite"
        suffix = 1
        while dest.exists():
            dest = target_dir / f"vishvadaan_{backup_type}_{stamp}_{suffix}.sqlite"
            suffix += 1
        try:
            self._sqlite_online_backup(self.db.db_path, dest)
            validation = self.validate_backup(dest)
            if not validation.is_valid:
                dest.unlink(missing_ok=True)
                raise BackupError(validation.message)
        except Exception as exc:
            dest.unlink(missing_ok=True)
            logger.exception("Automatic backup (%s) failed: %s", backup_type, exc)
            raise BackupError(f"Automatic backup failed: {exc}") from exc

        record = self._record_history(
            file_path=str(dest),
            file_name=dest.name,
            size_bytes=validation.size_bytes,
            sha256_hash=validation.sha256_hash,
            backup_type="manual",
            status="verified",
            notes=f"[{backup_type}] {validation.message}",
            created_by=None,
        )
        self.audit.log_event(
            action="backup_created",
            user_id=None,
            entity_type="backup",
            entity_id=record.id,
            details={"backup_type": backup_type, "file_name": dest.name, "size_bytes": validation.size_bytes},
        )
        if retention_count > 0:
            auto_files = sorted(
                target_dir.glob(f"vishvadaan_{backup_type}_*.sqlite"),
                key=lambda p: p.stat().st_mtime,
                reverse=True,
            )
            for old in auto_files[retention_count:]:
                old.unlink(missing_ok=True)
        return record

    def ensure_daily_backup(self, *, retention_count: int = 14) -> BackupRecord | None:
        """Create today's automatic backup if none exists yet."""
        today_prefix = f"vishvadaan_automatic_{datetime.now().strftime('%Y%m%d')}_"
        target_dir = self.resolve_backup_dir()
        if target_dir.exists() and any(target_dir.glob(f"{today_prefix}*.sqlite")):
            return None
        return self.create_automatic_backup(backup_type="automatic", retention_count=retention_count)

    @staticmethod
    def _sqlite_online_backup(src_path: Path, dest_path: Path) -> None:
        src_conn = sqlite3.connect(src_path)
        dest_conn = sqlite3.connect(dest_path)
        try:
            src_conn.backup(dest_conn)
            dest_conn.commit()
        finally:
            dest_conn.close()
            src_conn.close()
