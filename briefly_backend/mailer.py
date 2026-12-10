"""Outgoing email for sign-in codes and password resets.

Pick ONE provider by setting its secrets in .streamlit/secrets.toml (or environment variables):

  Resend      RESEND_API_KEY = "re_..."            EMAIL_FROM = "Briefly <no-reply@yourdomain.com>"
  SendGrid    SENDGRID_API_KEY = "SG...."          EMAIL_FROM = "no-reply@yourdomain.com"
  SMTP        SMTP_HOST = "smtp.gmail.com"   SMTP_PORT = "587"   SMTP_USER = "you@gmail.com"
              SMTP_PASSWORD = "16-char app password"            EMAIL_FROM = "Briefly <you@gmail.com>"

For local testing only: EMAIL_DEV_MODE = "console" prints the email to the server log instead of sending it.
Secrets are never logged.
"""
from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import parseaddr
from typing import Optional

from briefly_backend.errors import BackendError

logger = logging.getLogger("briefly_backend.mailer")


@dataclass(frozen=True)
class MailConfig:
    email_from: str = ""
    resend_api_key: str = ""
    sendgrid_api_key: str = ""
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    dev_mode: str = ""

    @property
    def provider(self) -> str:
        if self.resend_api_key:
            return "resend"
        if self.sendgrid_api_key:
            return "sendgrid"
        if self.smtp_host:
            return "smtp"
        if self.dev_mode.lower() == "console":
            return "console"
        return ""


class Mailer:
    def __init__(self, cfg: MailConfig):
        self.cfg = cfg
        self.sent: list[dict] = []  # last messages (console mode / tests); never holds API keys

    @property
    def configured(self) -> bool:
        return bool(self.cfg.provider) and (bool(self.cfg.email_from) or self.cfg.provider == "console")

    def send(self, to: str, subject: str, text: str, html: Optional[str] = None) -> None:
        if not self.configured:
            raise BackendError(
                "Email is not set up on this server yet, so codes cannot be sent. "
                "Ask the app owner to add an email provider (see SETUP.md)."
            )
        p = self.cfg.provider
        try:
            if p == "resend":
                self._resend(to, subject, text, html)
            elif p == "sendgrid":
                self._sendgrid(to, subject, text, html)
            elif p == "smtp":
                self._smtp(to, subject, text, html)
            else:
                logger.warning("EMAIL_DEV_MODE=console - email to %s: %s\n%s", to, subject, text)
            self.sent.append({"to": to, "subject": subject, "text": text})
            self.sent = self.sent[-20:]
        except BackendError:
            raise
        except Exception as exc:
            logger.error("email send failed provider=%s err=%s", p, type(exc).__name__)
            raise BackendError("We couldn't send the email right now. Please try again in a minute.") from exc

    # ------------------------------------------------------------------ providers
    def _resend(self, to: str, subject: str, text: str, html: Optional[str]) -> None:
        import requests

        r = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {self.cfg.resend_api_key}", "Content-Type": "application/json"},
            json={"from": self.cfg.email_from, "to": [to], "subject": subject, "text": text, **({"html": html} if html else {})},
            timeout=15,
        )
        if r.status_code >= 300:
            raise RuntimeError(f"resend status {r.status_code}")

    def _sendgrid(self, to: str, subject: str, text: str, html: Optional[str]) -> None:
        import requests

        name, addr = parseaddr(self.cfg.email_from)
        content = [{"type": "text/plain", "value": text}] + ([{"type": "text/html", "value": html}] if html else [])
        r = requests.post(
            "https://api.sendgrid.com/v3/mail/send",
            headers={"Authorization": f"Bearer {self.cfg.sendgrid_api_key}", "Content-Type": "application/json"},
            json={"personalizations": [{"to": [{"email": to}]}], "from": {"email": addr, **({"name": name} if name else {})},
                  "subject": subject, "content": content},
            timeout=15,
        )
        if r.status_code >= 300:
            raise RuntimeError(f"sendgrid status {r.status_code}")

    def _smtp(self, to: str, subject: str, text: str, html: Optional[str]) -> None:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.cfg.email_from, to, subject
        msg.set_content(text)
        if html:
            msg.add_alternative(html, subtype="html")
        ctx = ssl.create_default_context()
        if int(self.cfg.smtp_port) == 465:
            with smtplib.SMTP_SSL(self.cfg.smtp_host, 465, context=ctx, timeout=20) as s:
                if self.cfg.smtp_user:
                    s.login(self.cfg.smtp_user, self.cfg.smtp_password)
                s.send_message(msg)
        else:
            with smtplib.SMTP(self.cfg.smtp_host, int(self.cfg.smtp_port), timeout=20) as s:
                s.ehlo()
                s.starttls(context=ctx)
                s.ehlo()
                if self.cfg.smtp_user:
                    s.login(self.cfg.smtp_user, self.cfg.smtp_password)
                s.send_message(msg)


def code_email(code: str, purpose: str, minutes: int) -> tuple[str, str, str]:
    """(subject, text, html) for a 6-digit code email."""
    what = {
        "login": ("Your Briefly sign-in code", "Use this code to finish signing in to Briefly"),
        "reset": ("Reset your Briefly password", "Use this code to reset your Briefly password"),
        "enable_2fa": ("Confirm two-step verification", "Use this code to turn on two-step verification in Briefly"),
    }[purpose]
    text = (
        f"{what[1]}:\n\n    {code}\n\nThe code expires in {minutes} minutes and can be used once.\n"
        "If you didn't ask for this, you can ignore this email; your account is safe."
    )
    html = (
        f"<div style='font-family:Arial,sans-serif;color:#1c283f'><p>{what[1]}:</p>"
        f"<p style='font-size:28px;font-weight:700;letter-spacing:6px'>{code}</p>"
        f"<p>The code expires in {minutes} minutes and can be used once.</p>"
        "<p style='color:#5a6a8a'>If you didn't ask for this, you can ignore this email; your account is safe.</p></div>"
    )
    return what[0], text, html
