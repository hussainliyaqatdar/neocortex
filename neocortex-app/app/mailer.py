"""Outgoing email: invitations and password links.

Configure one of:
  RESEND_API_KEY                        HTTPS email API. Works on hosts that block SMTP (Render's free plan does).
  SMTP_HOST, SMTP_USERNAME, ...         Any SMTP server, with TLS.
With neither, a local run writes each message to data/outbox/ so the link can be opened by hand. A deployed app
with neither sends nothing. Message bodies and links are never logged."""
from __future__ import annotations

import logging
import os
import re
import secrets
import smtplib
import ssl
import time
from email.message import EmailMessage

import httpx

from .config import settings

log = logging.getLogger("neocortex.mail")
RESEND_URL = "https://api.resend.com/emails"
RESEND_TEST_SENDER = "NeoCortex <onboarding@resend.dev>"   # Resend's sender for trying things out
_LOCAL = re.compile(r"^https?://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$")


def _local_only() -> bool:
    deployed = os.getenv("RENDER") or settings.environment == "production"
    return not deployed and (not settings.public_base_url or bool(_LOCAL.match(settings.public_base_url)))


def mode() -> str:
    """resend, smtp, outbox (local files) or off."""
    if settings.resend_api_key:
        return "resend"
    if settings.smtp_host and (settings.mail_from or settings.smtp_username):
        return "smtp"
    return "outbox" if _local_only() else "off"


def http() -> httpx.Client:
    return httpx.Client(timeout=15, follow_redirects=False, headers={"User-Agent": "NeoCortex/1.0"})


def _message(to: str, subject: str, body: str, sender: str) -> EmailMessage:
    m = EmailMessage()
    m["From"], m["To"], m["Subject"] = sender, to, " ".join(subject.split())
    m.set_content(body)
    return m


def send(to: str, subject: str, body: str) -> str:
    """Returns sent, outbox, failed or off. Never raises: the caller decides what to tell the person."""
    how = mode()
    try:
        if how == "resend":
            with http() as c:
                r = c.post(RESEND_URL, headers={"Authorization": f"Bearer {settings.resend_api_key}"},
                           json={"from": settings.mail_from or RESEND_TEST_SENDER, "to": [to],
                                 "subject": " ".join(subject.split()), "text": body})
            if r.status_code >= 300:
                log.warning("The email service refused a message (HTTP %s).", r.status_code)
                return "failed"
            return "sent"
        if how == "smtp":
            msg = _message(to, subject, body, settings.mail_from or settings.smtp_username)
            tls = ssl.create_default_context()
            if settings.smtp_port == 465:
                server: smtplib.SMTP = smtplib.SMTP_SSL(settings.smtp_host, 465, timeout=15, context=tls)
            else:
                server = smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=15)
            with server:
                if settings.smtp_port != 465:
                    server.starttls(context=tls)          # raises if the server cannot, so nothing goes in clear text
                if settings.smtp_username:
                    server.login(settings.smtp_username, settings.smtp_password)
                server.send_message(msg)
            return "sent"
        if how == "outbox":
            folder = settings.mail_outbox_dir
            folder.mkdir(parents=True, exist_ok=True)
            name = f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}.eml"
            (folder / name).write_text(f"To: {to}\nSubject: {' '.join(subject.split())}\n\n{body}\n", encoding="utf-8")
            log.info("No email service is set up. A message was written to %s", folder / name)
            return "outbox"
        return "off"
    except Exception as e:  # noqa: BLE001
        log.warning("Could not send email: %s", type(e).__name__)
        return "failed"
