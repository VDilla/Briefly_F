"""Authentication: email + password (Argon2id), password reset and email two-step codes, sessions.

Security notes
- Passwords are stored only as Argon2id hashes (argon2-cffi). Plain text is never stored or logged.
- Session tokens are random 256-bit values; the database stores only their SHA-256 hash.
- 6-digit codes (sign-in, reset, enabling 2-step) are stored hashed, expire, are single-use and allow at most
  5 attempts. "Forgot password" answers the same way whether or not the email has an account.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import secrets
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Optional

from briefly_backend.db import transaction
from briefly_backend.errors import BackendError, PasswordRequired, SessionExpired, TwoFactorRequired

logger = logging.getLogger("briefly_backend.auth")

_IDLE_TIMEOUT = timedelta(minutes=10)
_MAX_FAILED = 5
_LOCKOUT_DURATION = timedelta(minutes=15)

# "Keep me signed in for" choices, in hours -> label
SESSION_CHOICES: dict[int, str] = {1: "1 hour", 6: "6 hours", 12: "12 hours", 24: "24 hours", 168: "7 days", 720: "30 days"}
DEFAULT_SESSION_HOURS = 24

CODE_MINUTES = {"login": 10, "reset": 15, "enable_2fa": 10}
MAX_CODE_ATTEMPTS = 5
RESEND_COOLDOWN_S = 30
RESET_REQUEST_COOLDOWN_S = 60
GENERIC_RESET_MESSAGE = "If an account exists, we've sent a reset email."

DEFAULT_SETTINGS = {
    "two_step": False,
    "require_password": True,
    "lock": False,
    "remind": True,
    "plan": True,
    "ann": True,
    "review": True,
    "dark": False,
    "session_hours": DEFAULT_SESSION_HOURS,
}
_BOOL_SETTINGS = {"lock", "remind", "plan", "ann", "review", "dark"}


def _now() -> datetime:
    return datetime.now(timezone.utc)


def normalize_email(email: str) -> str:
    return (email or "").strip().lower()


def valid_email(email: str) -> bool:
    em = normalize_email(email)
    return bool(re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]{2,}", em))


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def password_problems(password: str) -> list[str]:
    """Plain-language problems with a new password (empty list = OK). Same rules for sign-up and reset."""
    pw = password or ""
    out = []
    if len(pw) < 8:
        out.append("Use at least 8 characters.")
    if not re.search(r"[A-Za-z]", pw):
        out.append("Include at least one letter.")
    if not re.search(r"\d", pw):
        out.append("Include at least one number.")
    return out


def _check_new_password(password: str, confirm: Optional[str] = None) -> None:
    probs = password_problems(password)
    if probs:
        raise BackendError("Password: " + " ".join(probs))
    if confirm is not None and confirm != password:
        raise BackendError("The passwords do not match.")


def hash_password(password: str) -> str:
    try:
        from argon2 import PasswordHasher
    except ImportError:
        # Production must have argon2-cffi (it is in requirements.txt). Only the offline test-suite may opt in
        # to this fallback, so a missing package can never silently weaken real password storage.
        if os.getenv("BRIEFLY_ALLOW_PBKDF2_FALLBACK") != "1":
            raise BackendError("Password hashing library (argon2-cffi) is not installed on the server.")
        salt = os.urandom(16)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
        return f"pbkdf2_sha256${salt.hex()}${dk.hex()}"
    return PasswordHasher().hash(password)


def verify_password(password: str, stored_hash: Optional[str]) -> bool:
    if not stored_hash or not password:
        return False
    if stored_hash.startswith("pbkdf2_sha256$"):
        _, salt_hex, dk_hex = stored_hash.split("$", 2)
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), 200_000)
        return hmac.compare_digest(dk.hex(), dk_hex)
    try:
        from argon2 import PasswordHasher

        return PasswordHasher().verify(stored_hash, password)
    except Exception:
        return False


def _code_hash(row_id: str, code: str) -> str:
    return hashlib.sha256(f"{row_id}:{code.strip()}".encode("utf-8")).hexdigest()


def _new_code() -> str:
    return f"{secrets.randbelow(1_000_000):06d}"


def mask_email(email: str) -> str:
    name, _, dom = (email or "").partition("@")
    if not dom:
        return email
    return (name[:2] + "•" * max(1, len(name) - 2)) + "@" + dom


def _session_hours(settings: Optional[dict]) -> int:
    try:
        h = int((settings or {}).get("session_hours", DEFAULT_SESSION_HOURS))
    except (TypeError, ValueError):
        h = DEFAULT_SESSION_HOURS
    return h if h in SESSION_CHOICES else DEFAULT_SESSION_HOURS


class AuthService:
    def __init__(self, pool: Any, default_quota_mb: float = 50.0, mailer: Any = None):
        self.pool = pool
        self.default_quota_mb = default_quota_mb
        self.mailer = mailer

    # ------------------------------------------------------------------ sessions
    def _create_session(self, cur: Any, uid: str, settings: Optional[dict]) -> tuple[str, datetime]:
        token = secrets.token_urlsafe(32)
        now = _now()
        expires = now + timedelta(hours=_session_hours(settings))
        cur.execute(
            """
            INSERT INTO sessions (token_hash, user_id, created_at, last_seen_at, expires_at)
            VALUES (%s, %s, %s, %s, %s)
            """,
            (hash_token(token), str(uid), now, now, expires),
        )
        return token, expires

    def validate_session(self, token: Optional[str]) -> str:
        uid, _ = self.session_info(token)
        return uid

    def session_info(self, token: Optional[str]) -> tuple[str, datetime]:
        """(user_id, expires_at) for a live session, else SessionExpired."""
        if not token:
            raise SessionExpired("Please sign in to continue.")
        t_hash = hash_token(token)
        now = _now()
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT s.user_id, s.last_seen_at, s.expires_at, u.settings
                    FROM sessions s
                    JOIN users u ON u.id = s.user_id
                    WHERE s.token_hash = %s
                    """,
                    (t_hash,),
                )
                row = cur.fetchone()
                if not row:
                    raise SessionExpired("Your session has ended. Please sign in again.")
                uid, last_seen, expires_at, settings = row
                if expires_at <= now:
                    cur.execute("DELETE FROM sessions WHERE token_hash = %s", (t_hash,))
                    raise SessionExpired("Your session has expired. Please sign in again.")
                if bool((settings or {}).get("lock", False)) and (now - last_seen) > _IDLE_TIMEOUT:
                    cur.execute("DELETE FROM sessions WHERE token_hash = %s", (t_hash,))
                    raise SessionExpired("Locked after 10 minutes of inactivity. Please sign in again.")
                cur.execute("UPDATE sessions SET last_seen_at = %s WHERE token_hash = %s", (now, t_hash))
                return str(uid), expires_at

    def sign_out(self, token: Optional[str]) -> None:
        if not token:
            return
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM sessions WHERE token_hash = %s", (hash_token(token),))

    # ------------------------------------------------------------------ sign up / sign in
    def sign_up(self, email: str, password: str = "", name: str = "", course: str = "",
                password_confirm: Optional[str] = None) -> tuple[str, str, datetime]:
        em = normalize_email(email)
        if not valid_email(em):
            raise BackendError("Please enter a valid email address.")
        _check_new_password(password, password_confirm)
        uid = str(uuid.uuid4())
        settings = dict(DEFAULT_SETTINGS)
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM users WHERE email = %s", (em,))
                if cur.fetchone():
                    raise BackendError("An account with this email already exists. Sign in, or use Forgot password.")
                cur.execute(
                    """
                    INSERT INTO users (id, email, password_hash, require_password, name, course, settings, quota_mb)
                    VALUES (%s, %s, %s, %s, %s, %s, %s::jsonb, %s)
                    """,
                    (uid, em, hash_password(password), True, (name or "").strip() or "Student",
                     (course or "").strip(), json.dumps(settings), self.default_quota_mb),
                )
                token, expires = self._create_session(cur, uid, settings)
        return uid, token, expires

    def sign_in(self, email: str, password: str = "", totp_code: Optional[str] = None) -> tuple[str, str, datetime]:
        """Email + password. Raises TwoFactorRequired (after sending a code) when 2-step is on."""
        em = normalize_email(email)
        if not em or not password:
            raise PasswordRequired("Enter your email and password.") if em else BackendError("Please enter your email address.")
        now = _now()
        bad = BackendError("Incorrect email or password. If you have never set a password, use Forgot password?")
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, password_hash, require_password, failed_attempts, locked_until, totp_enabled, totp_secret, settings, email
                    FROM users WHERE email = %s
                    """,
                    (em,),
                )
                row = cur.fetchone()
                if not row:
                    hash_password("timing-equaliser-0")  # similar time whether or not the account exists
                    raise bad
                uid, pw_hash, _req, failed, locked_until, totp_enabled, totp_secret, settings, real_email = row
                if locked_until and locked_until > now:
                    raise BackendError("Too many failed attempts. Please wait 15 minutes and try again.")
                if not verify_password(password, pw_hash):
                    new_failed = (failed or 0) + 1
                    new_lock = (now + _LOCKOUT_DURATION) if new_failed >= _MAX_FAILED else None
                    cur.execute("UPDATE users SET failed_attempts = %s, locked_until = %s WHERE id = %s",
                                (new_failed, new_lock, uid))
                    raise bad
                if totp_enabled and totp_secret:  # legacy authenticator-app 2FA, still honoured
                    import pyotp

                    if not totp_code or not pyotp.TOTP(totp_secret).verify(totp_code.strip(), valid_window=1):
                        raise BackendError("Please enter a valid two-step verification code.")
                cur.execute("UPDATE users SET failed_attempts = 0, locked_until = NULL WHERE id = %s", (uid,))
                if not (settings or {}).get("two_step"):
                    token, expires = self._create_session(cur, str(uid), settings)
                    return str(uid), token, expires
        # 2-step verification: password was right, now prove access to the email inbox.
        challenge = self._issue_code(str(uid), "login", real_email, reuse_recent=True)
        raise TwoFactorRequired(
            f"We sent a 6-digit code to {mask_email(real_email)}. It expires in {CODE_MINUTES['login']} minutes.",
            challenge=challenge, resend_in=RESEND_COOLDOWN_S, masked_email=mask_email(real_email),
        )

    # ------------------------------------------------------------------ codes
    def _issue_code(self, uid: str, purpose: str, email: str, *, cooldown_s: int = RESEND_COOLDOWN_S,
                    reuse_recent: bool = False) -> str:
        """Invalidate older codes of this purpose, create + email a new one. Returns an opaque challenge token.

        reuse_recent (sign-in): if a still-valid code was emailed moments ago, point a new challenge at it
        instead of refusing ("wait 30 s") or sending another email.
        """
        if self.mailer is None or not self.mailer.configured:
            raise BackendError("Email is not set up on this server yet, so codes cannot be sent. See SETUP.md.")
        now = _now()
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT created_at FROM auth_codes WHERE user_id = %s AND purpose = %s ORDER BY created_at DESC LIMIT 1",
                    (uid, purpose),
                )
                last = cur.fetchone()
                if last and reuse_recent and (now - last[0]).total_seconds() < cooldown_s:
                    cur.execute(
                        """
                        SELECT id, user_id, code_hash, attempts, expires_at, used_at FROM auth_codes
                        WHERE user_id = %s AND purpose = %s AND used_at IS NULL ORDER BY created_at DESC LIMIT 1
                        """,
                        (uid, purpose),
                    )
                    live = cur.fetchone()
                    if live and live[4] > now and (live[3] or 0) < MAX_CODE_ATTEMPTS:
                        challenge = secrets.token_urlsafe(24)
                        cur.execute("UPDATE auth_codes SET challenge_hash = %s WHERE id = %s", (hash_token(challenge), live[0]))
                        return challenge
                if last and not reuse_recent and (now - last[0]).total_seconds() < cooldown_s:
                    wait = int(cooldown_s - (now - last[0]).total_seconds()) + 1
                    raise BackendError(f"Please wait {wait} seconds before asking for a new code.")
                cur.execute("UPDATE auth_codes SET used_at = %s WHERE user_id = %s AND purpose = %s AND used_at IS NULL",
                            (now, uid, purpose))
                row_id = str(uuid.uuid4())
                code = _new_code()
                challenge = secrets.token_urlsafe(24)
                cur.execute(
                    """
                    INSERT INTO auth_codes (id, user_id, purpose, code_hash, challenge_hash, attempts, expires_at, created_at)
                    VALUES (%s, %s, %s, %s, %s, 0, %s, %s)
                    """,
                    (row_id, uid, purpose, _code_hash(row_id, code), hash_token(challenge),
                     now + timedelta(minutes=CODE_MINUTES[purpose]), now),
                )
        from briefly_backend.mailer import code_email

        subject, text, html = code_email(code, purpose, CODE_MINUTES[purpose])
        self.mailer.send(email, subject, text, html)
        return challenge

    def _check_code(self, cur: Any, row: Optional[tuple], code: str) -> str:
        """Validate a code row (id, user_id, code_hash, attempts, expires_at, used_at). Returns user_id."""
        if not row:
            raise BackendError("That code is not valid any more. Please ask for a new code.")
        row_id, uid, c_hash, attempts, expires_at, used_at = row
        now = _now()
        if used_at is not None:
            raise BackendError("That code has already been used or replaced. Please ask for a new code.")
        if expires_at <= now:
            cur.execute("UPDATE auth_codes SET used_at = %s WHERE id = %s", (now, row_id))
            raise BackendError("That code has expired. Please ask for a new code.")
        if (attempts or 0) >= MAX_CODE_ATTEMPTS:
            cur.execute("UPDATE auth_codes SET used_at = %s WHERE id = %s", (now, row_id))
            raise BackendError("Too many wrong attempts. Please ask for a new code.")
        clean = re.sub(r"\D", "", code or "")
        if len(clean) != 6 or not hmac.compare_digest(_code_hash(str(row_id), clean), c_hash):
            cur.execute("UPDATE auth_codes SET attempts = attempts + 1 WHERE id = %s", (row_id,))
            left = MAX_CODE_ATTEMPTS - (attempts or 0) - 1
            if left <= 0:
                cur.execute("UPDATE auth_codes SET used_at = %s WHERE id = %s", (now, row_id))
                raise BackendError("Too many wrong attempts. Please ask for a new code.")
            raise BackendError(f"That code is not right. {left} attempt{'s' if left != 1 else ''} left.")
        cur.execute("UPDATE auth_codes SET used_at = %s WHERE id = %s", (now, row_id))
        return str(uid)

    def verify_login_code(self, challenge: str, code: str) -> tuple[str, str, datetime]:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, user_id, code_hash, attempts, expires_at, used_at FROM auth_codes WHERE challenge_hash = %s AND purpose = %s",
                    (hash_token(challenge or ""), "login"),
                )
                row = cur.fetchone()
                try:
                    uid = self._check_code(cur, row, code)
                except BackendError as exc:
                    err = exc
                else:
                    err = None
        if err:  # commit the attempt counter before reporting the error
            raise err
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT settings FROM users WHERE id = %s", (uid,))
                srow = cur.fetchone()
                token, expires = self._create_session(cur, uid, srow[0] if srow else None)
        return uid, token, expires

    def resend_login_code(self, challenge: str) -> str:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "SELECT id, user_id, code_hash, attempts, expires_at, used_at FROM auth_codes WHERE challenge_hash = %s AND purpose = %s",
                    (hash_token(challenge or ""), "login"),
                )
                row = cur.fetchone()
                if not row:
                    raise BackendError("Your sign-in attempt has expired. Please sign in again.")
                uid = str(row[1])
                cur.execute("SELECT email FROM users WHERE id = %s", (uid,))
                em = cur.fetchone()
        if not em:
            raise BackendError("Your sign-in attempt has expired. Please sign in again.")
        return self._issue_code(uid, "login", em[0])

    # ------------------------------------------------------------------ forgot password
    def request_password_reset(self, email: str) -> str:
        em = normalize_email(email)
        if not valid_email(em):
            raise BackendError("Please enter a valid email address.")
        if self.mailer is None or not self.mailer.configured:
            raise BackendError("Email is not set up on this server yet, so reset emails cannot be sent. See SETUP.md.")
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM users WHERE email = %s", (em,))
                row = cur.fetchone()
        if row:
            try:
                self._issue_code(str(row[0]), "reset", em, cooldown_s=RESET_REQUEST_COOLDOWN_S)
            except BackendError as exc:  # never reveal whether the account exists
                logger.info("reset code not sent: %s", exc)
        return GENERIC_RESET_MESSAGE

    def reset_password(self, email: str, code: str, new_password: str, confirm: Optional[str] = None) -> None:
        _check_new_password(new_password, confirm)
        em = normalize_email(email)
        err: Optional[BackendError] = None
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM users WHERE email = %s", (em,))
                u = cur.fetchone()
                row = None
                if u:
                    cur.execute(
                        """
                        SELECT id, user_id, code_hash, attempts, expires_at, used_at FROM auth_codes
                        WHERE user_id = %s AND purpose = %s AND used_at IS NULL ORDER BY created_at DESC LIMIT 1
                        """,
                        (str(u[0]), "reset"),
                    )
                    row = cur.fetchone()
                try:
                    uid = self._check_code(cur, row, code)
                except BackendError as exc:
                    err = exc
        if err:
            raise err
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    UPDATE users SET password_hash = %s, require_password = TRUE, failed_attempts = 0, locked_until = NULL,
                    updated_at = now() WHERE id = %s
                    """,
                    (hash_password(new_password), uid),
                )
                cur.execute("DELETE FROM sessions WHERE user_id = %s", (uid,))  # sign out everywhere

    # ------------------------------------------------------------------ 2-step settings
    def start_enable_two_step(self, user_id: str) -> dict:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT email FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
        if not row:
            raise SessionExpired("Account not found.")
        self._issue_code(user_id, "enable_2fa", row[0])
        return {"masked_email": mask_email(row[0]), "resend_in": RESEND_COOLDOWN_S, "minutes": CODE_MINUTES["enable_2fa"]}

    def confirm_enable_two_step(self, user_id: str, code: str) -> dict:
        err: Optional[BackendError] = None
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    """
                    SELECT id, user_id, code_hash, attempts, expires_at, used_at FROM auth_codes
                    WHERE user_id = %s AND purpose = %s AND used_at IS NULL ORDER BY created_at DESC LIMIT 1
                    """,
                    (user_id, "enable_2fa"),
                )
                row = cur.fetchone()
                try:
                    self._check_code(cur, row, code)
                except BackendError as exc:
                    err = exc
        if err:
            raise err
        return self._set_setting(user_id, "two_step", True)

    def disable_two_step(self, user_id: str, password: str) -> dict:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT password_hash FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
        if not row:
            raise SessionExpired("Account not found.")
        if not verify_password(password, row[0]):
            raise BackendError("Your password is incorrect.")
        return self._set_setting(user_id, "two_step", False)

    # ------------------------------------------------------------------ profile & settings
    def get_profile(self, user_id: str) -> dict:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT name, course, settings, require_password FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row:
                    raise SessionExpired("Account not found.")
                merged = {**DEFAULT_SETTINGS, **(row[2] or {}), "require_password": bool(row[3])}
                merged["session_hours"] = _session_hours(merged)
                return {"name": row[0], "course": row[1], "settings": merged}

    def save_profile(self, user_id: str, name: str, course: str) -> dict:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET name = %s, course = %s, updated_at = now() WHERE id = %s",
                    ((name or "").strip() or "Student", (course or "").strip(), user_id),
                )
        return self.get_profile(user_id)

    def _set_setting(self, user_id: str, key: str, value: Any) -> dict:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT settings FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row:
                    raise SessionExpired("Account not found.")
                merged = {**DEFAULT_SETTINGS, **(row[0] or {}), key: value}
                cur.execute("UPDATE users SET settings = %s::jsonb, updated_at = now() WHERE id = %s",
                            (json.dumps(merged), user_id))
        return self.get_profile(user_id)

    def save_settings(self, user_id: str, updates: dict) -> dict:
        """Toggles and 'keep me signed in for'. Two-step can only change through its verified flow."""
        clean: dict[str, Any] = {k: bool(v) for k, v in (updates or {}).items() if k in _BOOL_SETTINGS}
        if "session_hours" in (updates or {}):
            try:
                h = int(updates["session_hours"])
            except (TypeError, ValueError):
                h = -1
            if h not in SESSION_CHOICES:
                raise BackendError("Choose one of the listed sign-in durations.")
            clean["session_hours"] = h
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT settings FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row:
                    raise SessionExpired("Account not found.")
                merged = {**DEFAULT_SETTINGS, **(row[0] or {}), **clean}
                cur.execute("UPDATE users SET settings = %s::jsonb, updated_at = now() WHERE id = %s",
                            (json.dumps(merged), user_id))
        return self.get_profile(user_id)

    def set_password_enabled(self, user_id: str, enabled: bool, new_password: str = "") -> dict:
        """Kept for API compatibility. Passwords are now required for every account."""
        if not enabled:
            raise BackendError("A password is required for every account, so it cannot be turned off.")
        _check_new_password(new_password)
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("UPDATE users SET password_hash = %s, require_password = TRUE, updated_at = now() WHERE id = %s",
                            (hash_password(new_password), user_id))
        return self.get_profile(user_id)

    def change_password(self, user_id: str, old: str, new: str, confirm: Optional[str] = None) -> None:
        _check_new_password(new, confirm)
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT password_hash, require_password FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row:
                    raise SessionExpired("Account not found.")
                pw_hash, _ = row
                if pw_hash and not verify_password(old or "", pw_hash):
                    raise BackendError("Your current password is incorrect.")
                cur.execute(
                    "UPDATE users SET password_hash = %s, require_password = TRUE, updated_at = now() WHERE id = %s",
                    (hash_password(new), user_id),
                )

    def delete_account(self, user_id: str) -> None:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM users WHERE id = %s", (user_id,))

    # ------------------------------------------------------------------ legacy authenticator-app TOTP (unchanged)
    def setup_totp(self, user_id: str) -> dict:
        import pyotp

        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT email FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row:
                    raise SessionExpired("Account not found.")
                secret = pyotp.random_base32()
                uri = pyotp.TOTP(secret).provisioning_uri(name=row[0], issuer_name="Briefly")
                cur.execute("UPDATE users SET totp_secret = %s WHERE id = %s", (secret, user_id))
        return {"secret": secret, "otpauth_uri": uri}

    def verify_totp(self, user_id: str, code: str) -> bool:
        import pyotp

        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT totp_secret FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row or not row[0]:
                    raise BackendError("Two-step setup has not been started.")
                if not pyotp.TOTP(row[0]).verify((code or "").strip(), valid_window=1):
                    raise BackendError("Invalid verification code.")
                cur.execute("UPDATE users SET totp_enabled = TRUE WHERE id = %s", (user_id,))
        return True

    def disable_totp(self, user_id: str, password: str) -> None:
        with transaction(self.pool) as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT password_hash, require_password FROM users WHERE id = %s", (user_id,))
                row = cur.fetchone()
                if not row:
                    raise SessionExpired("Account not found.")
                if not verify_password(password, row[0]):
                    raise BackendError("Incorrect password.")
                cur.execute("UPDATE users SET totp_enabled = FALSE, totp_secret = NULL WHERE id = %s", (user_id,))
