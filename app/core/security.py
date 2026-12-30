"""Argon2id password hashing and verification utilities.

Passwords are never stored, returned, or logged in plaintext.
"""

from __future__ import annotations

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

_HASHER = PasswordHasher()

MIN_PASSWORD_LENGTH = 8


class PasswordPolicyError(ValueError):
    """Raised when a password does not satisfy minimum security rules."""


def validate_password_policy(password: str) -> None:
    """Validate basic password strength rules for local desktop accounts."""
    if not password or len(password) < MIN_PASSWORD_LENGTH:
        raise PasswordPolicyError(
            f"Password must be at least {MIN_PASSWORD_LENGTH} characters long."
        )
    if password.strip() != password:
        raise PasswordPolicyError("Password cannot start or end with whitespace.")


def hash_password(password: str) -> str:
    """Hash a plaintext password using Argon2id."""
    validate_password_policy(password)
    return _HASHER.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    """Verify a plaintext password against an Argon2 hash."""
    if not password_hash or not password:
        return False
    try:
        return _HASHER.verify(password_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


def needs_rehash(password_hash: str) -> bool:
    """Return True if the stored Argon2 hash should be upgraded."""
    try:
        return _HASHER.check_needs_rehash(password_hash)
    except InvalidHashError:
        return False
