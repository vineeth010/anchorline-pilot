"""Outbound SMTP email sender via Gmail STARTTLS (PRD §13, §14)."""

from __future__ import annotations

import smtplib
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

from anchorline.settings import Settings


def send_plain_email(
    settings: Settings,
    to_address: str,
    subject: str,
    body: str,
    in_reply_to: str | None = None,
    references: str | None = None,
    timeout_sec: float = 25.0,
) -> str:
    """Send a plain-text email via smtp.gmail.com:587 STARTTLS and return Message-ID."""
    if not settings.gmail_address or not settings.gmail_app_password:
        raise RuntimeError("Missing GMAIL_ADDRESS or GMAIL_APP_PASSWORD.")

    msg = EmailMessage()
    msg_id = make_msgid(domain="anchorline-pilot.local")
    msg["Message-ID"] = msg_id
    msg["Date"] = formatdate(localtime=False)
    msg["From"] = settings.gmail_address
    msg["To"] = to_address
    msg["Subject"] = subject

    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = references or in_reply_to

    msg.set_content(body)

    # Strip spaces from 16-char Gmail App Password if formatted in 4x4 groups
    app_pwd = settings.gmail_app_password.replace(" ", "")

    with smtplib.SMTP("smtp.gmail.com", 587, timeout=timeout_sec) as smtp:
        smtp.ehlo()
        smtp.starttls()
        smtp.ehlo()
        smtp.login(settings.gmail_address, app_pwd)
        smtp.send_message(msg)

    return msg_id
