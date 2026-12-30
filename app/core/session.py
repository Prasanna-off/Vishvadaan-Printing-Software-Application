"""Local session state and 15-minute inactivity timeout management."""

from __future__ import annotations

import time
from collections.abc import Callable

from app.core.permissions import AuthenticatedUser

DEFAULT_INACTIVITY_TIMEOUT_SECONDS = 15 * 60  # 15 minutes


class SessionManager:
    """Tracks the authenticated user, lock state, and inactivity expiration."""

    def __init__(
        self,
        timeout_seconds: int = DEFAULT_INACTIVITY_TIMEOUT_SECONDS,
        *,
        clock: Callable[[], float] | None = None,
    ) -> None:
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive.")
        self.timeout_seconds = int(timeout_seconds)
        self._clock: Callable[[], float] = clock or time.monotonic
        self._user: AuthenticatedUser | None = None
        self._locked: bool = False
        self._last_activity: float | None = None

    @property
    def current_user(self) -> AuthenticatedUser | None:
        return self._user

    @property
    def is_authenticated(self) -> bool:
        return self._user is not None

    @property
    def is_locked(self) -> bool:
        return self._locked

    @property
    def is_active_session(self) -> bool:
        return self._user is not None and not self._locked

    def start_session(self, user: AuthenticatedUser) -> None:
        """Begin an unlocked session for ``user``."""
        self._user = user
        self._locked = False
        self._last_activity = self._clock()

    def record_activity(self) -> None:
        """Reset the inactivity timer when a genuine user action occurs."""
        if self.is_active_session:
            self._last_activity = self._clock()

    def seconds_since_activity(self) -> float:
        if self._last_activity is None:
            return 0.0
        return max(0.0, self._clock() - self._last_activity)

    def remaining_seconds(self) -> float:
        if not self.is_active_session:
            return 0.0
        return max(0.0, self.timeout_seconds - self.seconds_since_activity())

    def check_timeout(self) -> bool:
        """Lock the session if idle >= timeout. Returns True if newly locked."""
        if not self.is_active_session:
            return False
        if self.seconds_since_activity() >= self.timeout_seconds:
            self._locked = True
            return True
        return False

    def lock(self) -> None:
        """Manually lock the current session, keeping the user identity for unlock."""
        if self._user is not None:
            self._locked = True

    def unlock(self, user: AuthenticatedUser) -> None:
        """Unlock after successful re-authentication."""
        self._user = user
        self._locked = False
        self._last_activity = self._clock()

    def end_session(self) -> AuthenticatedUser | None:
        """Clear the current user session and return the previous user (if any)."""
        previous = self._user
        self._user = None
        self._locked = False
        self._last_activity = None
        return previous
