"""Phase 9.2 — Backup, Restore, Security & Reliability tests."""

from __future__ import annotations

from pathlib import Path

import pytest

from app.services.auth_service import AuthenticationError
from app.services.backup_service import BackupError
from tests.test_phase8_1 import _make_env


def test_phase9_2_automatic_daily_exit_backup_and_retention(tmp_path: Path) -> None:
    cfg, db, _log, _audit, _auth, _s, backup, _sess, _t, _p, _c, _pr, donations, _ch, _v, _r, _e, admin = _make_env(tmp_path)
    try:
        donations.create_donation(
            admin,
            donor_name="Auto Backup Donor",
            donation_date="2026-12-28",
            amount_paise=100000,
            payment_method="Cash",
        )
        daily = backup.ensure_daily_backup(retention_count=2)
        assert daily is not None
        assert daily.status == "verified"
        assert Path(daily.file_path).exists()

        # Second call on same day returns None (no duplicate daily backup)
        assert backup.ensure_daily_backup(retention_count=2) is None

        # Exit backups respect retention_count=2 without overwriting
        b1 = backup.create_automatic_backup(backup_type="exit", retention_count=2)
        b2 = backup.create_automatic_backup(backup_type="exit", retention_count=2)
        b3 = backup.create_automatic_backup(backup_type="exit", retention_count=2)
        assert len({b1.file_path, b2.file_path, b3.file_path}) == 3
        exit_files = list(backup.resolve_backup_dir().glob("vishvadaan_exit_*.sqlite"))
        assert len(exit_files) == 2
    finally:
        db.dispose()


def test_phase9_2_corrupt_backup_rejected_and_live_db_preserved(tmp_path: Path) -> None:
    cfg, db, _log, _audit, auth, _s, backup, _sess, _t, _p, _c, _pr, donations, _ch, _v, _r, _e, admin = _make_env(tmp_path)
    try:
        d = donations.create_donation(
            admin,
            donor_name="Protected Donor",
            donation_date="2026-12-28",
            amount_paise=50000,
            payment_method="Cash",
        )
        corrupt_path = tmp_path / "corrupt.sqlite"
        corrupt_path.write_bytes(b"NOT A SQLITE DATABASE")
        val = backup.validate_backup(corrupt_path)
        assert val.is_valid is False

        with pytest.raises(BackupError):
            backup.restore_backup(admin, corrupt_path)

        # Live DB remains intact
        assert donations.get_donation(admin, d.id).donor_name == "Protected Donor"
        # Invalid login fails safely
        with pytest.raises(AuthenticationError):
            auth.authenticate("admin", "WrongPassword!")
    finally:
        db.dispose()
