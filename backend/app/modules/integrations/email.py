"""Sending email. Callers depend on EmailSender, not on a provider."""

import asyncio
import html
import smtplib
import ssl
from abc import ABC, abstractmethod
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import make_msgid

from app.core.config import Settings


class DeliveryError(RuntimeError):
    """The message was not accepted for delivery."""


class BouncedError(DeliveryError):
    """The address was refused for good; trying again cannot help."""


@dataclass(frozen=True)
class OutgoingEmail:
    to: str
    subject: str
    body: str
    calendar_link: str | None = None
    unsubscribe_url: str | None = None


def _write_body(message: EmailMessage, email: OutgoingEmail) -> None:
    """Plain text, plus a button version when there is a calendar link."""
    link = email.calendar_link
    # Older rows hold an invitation file here, not a link.
    if not link or not link.startswith("https://"):
        message.set_content(email.body)
        return
    message.set_content(f"{email.body}\n\nAdd to Google Calendar: {link}")
    text = html.escape(email.body).replace("\n", "<br>")
    message.add_alternative(
        f'<div style="font-family:sans-serif">{text}<p><a href="{html.escape(link)}" '
        'style="background:#1a73e8;color:#fff;padding:10px 16px;border-radius:6px;'
        'text-decoration:none;display:inline-block">Add to Google Calendar</a></p></div>',
        subtype="html",
    )


class EmailSender(ABC):
    # False means messages are recorded only and never leave the system.
    delivers: bool

    @abstractmethod
    async def send(self, email: OutgoingEmail) -> str | None:
        """Hand the message over and return the provider's message id."""


class OutboxSender(EmailSender):
    """Used until a mail account is configured. Nothing leaves HireFlow."""

    delivers = False

    async def send(self, email: OutgoingEmail) -> str | None:
        return None


class SmtpSender(EmailSender):
    """SMTP with STARTTLS and certificate checking (works with a Gmail app password)."""

    delivers = True

    def __init__(self, host: str, port: int, user: str, password: str, sender: str) -> None:
        self._host, self._port = host, port
        self._user, self._password, self._sender = user, password, sender

    async def send(self, email: OutgoingEmail) -> str | None:
        return await asyncio.to_thread(self._send, email)

    def _send(self, email: OutgoingEmail) -> str:
        try:
            # EmailMessage refuses line breaks in headers, which blocks header injection.
            message = EmailMessage()
            message["From"] = self._sender
            message["To"] = email.to
            message["Subject"] = email.subject
            message["Message-ID"] = make_msgid()
            if email.unsubscribe_url:
                message["List-Unsubscribe"] = f"<{email.unsubscribe_url}>"
            _write_body(message, email)
            with smtplib.SMTP(self._host, self._port, timeout=20) as smtp:
                smtp.starttls(context=ssl.create_default_context())
                smtp.login(self._user, self._password)
                smtp.send_message(message)
        except smtplib.SMTPRecipientsRefused as exc:
            codes = [code for code, _ in exc.recipients.values()]
            kind = BouncedError if codes and min(codes) >= 500 else DeliveryError
            raise kind("Mail server refused the recipient's address") from exc
        except (OSError, smtplib.SMTPException, ValueError) as exc:
            raise DeliveryError(f"Mail server refused the message: {type(exc).__name__}") from exc
        return message["Message-ID"]


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.smtp_host and settings.smtp_user and settings.smtp_password:
        return SmtpSender(
            settings.smtp_host,
            settings.smtp_port,
            settings.smtp_user,
            settings.smtp_password,
            settings.email_from or settings.smtp_user,
        )
    return OutboxSender()
