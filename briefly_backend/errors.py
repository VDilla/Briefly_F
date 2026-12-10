"""Student-safe backend exceptions."""
from __future__ import annotations


class BackendError(Exception):
    """Raise with a message that is safe to show to the student."""


class SessionExpired(BackendError):
    """Raised when a session has expired or been locked due to inactivity."""


class PasswordRequired(BackendError):
    """Raised on sign-in when the account has password login enabled."""


class TwoFactorRequired(BackendError):
    """Password was correct; a 6-digit code was emailed and must be entered to finish signing in."""

    def __init__(self, message: str, *, challenge: str = "", resend_in: int = 30, masked_email: str = ""):
        super().__init__(message)
        self.challenge = challenge
        self.resend_in = resend_in
        self.masked_email = masked_email
