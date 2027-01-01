"""Reading candidates' email replies. Read-only: nothing is marked, moved or deleted."""

import asyncio
import email
import imaplib
import re
import ssl
from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import date, datetime
from email import policy
from email.utils import parseaddr, parsedate_to_datetime

from app.core.config import Settings
from app.modules.integrations.google_auth import IntegrationError

MAX_REPLIES = 3
MAX_CHARACTERS = 1500
_MAX_BYTES = 200_000
_MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
_ADDRESS = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# Where the quoted copy of our own message begins.
_QUOTE_START = re.compile(r"^(On .+wrote:|-{2,}\s*Original Message\s*-{2,}|From: .+)$", re.I)


@dataclass(frozen=True)
class Reply:
    received: datetime | None
    subject: str
    text: str


def new_text(body: str) -> str:
    """What the person wrote, without the quoted earlier messages."""
    kept: list[str] = []
    for line in body.replace("\r\n", "\n").split("\n"):
        stripped = line.strip()
        if _QUOTE_START.match(stripped) or (stripped.startswith("On ") and "<" in stripped):
            break
        if not stripped.startswith(">"):
            kept.append(line.rstrip())
    return "\n".join(kept).strip()[:MAX_CHARACTERS]


def parse_reply(raw: bytes, sender: str) -> Reply | None:
    message = email.message_from_bytes(raw, policy=policy.default)
    # The server's search matches parts of addresses, so the sender is compared exactly.
    if parseaddr(str(message.get("From", "")))[1].lower() != sender.lower():
        return None
    part = message.get_body(preferencelist=("plain",))
    if part is None:
        return None
    try:
        received = parsedate_to_datetime(str(message.get("Date")))
    except (TypeError, ValueError):
        received = None
    return Reply(received, str(message.get("Subject", ""))[:200], new_text(part.get_content()))


class Inbox(ABC):
    connected: bool

    @abstractmethod
    async def replies_from(self, senders: list[str], since: date) -> dict[str, list[Reply]]:
        """Recent messages from each address, newest first."""


class NoInbox(Inbox):
    connected = False

    async def replies_from(self, senders: list[str], since: date) -> dict[str, list[Reply]]:
        return {}


class ImapInbox(Inbox):
    """IMAP over TLS with certificate checking (a Gmail app password works)."""

    connected = True

    def __init__(self, host: str, port: int, user: str, password: str) -> None:
        self._host, self._port = host, port
        self._user, self._password = user, password

    async def replies_from(self, senders: list[str], since: date) -> dict[str, list[Reply]]:
        return await asyncio.to_thread(self._read, senders, since)

    def _read(self, senders: list[str], since: date) -> dict[str, list[Reply]]:
        after = f"{since.day:02d}-{_MONTHS[since.month - 1]}-{since.year}"
        found: dict[str, list[Reply]] = {}
        try:
            context = ssl.create_default_context()
            with imaplib.IMAP4_SSL(self._host, self._port, ssl_context=context, timeout=20) as box:
                box.login(self._user, self._password)
                box.select("INBOX", readonly=True)
                for sender in senders:
                    # Anything that is not a plain address never reaches the search command.
                    if not _ADDRESS.fullmatch(sender):
                        continue
                    _, data = box.search(None, "FROM", f'"{sender}"', "SINCE", after)
                    replies = []
                    for number in reversed(data[0].split()[-MAX_REPLIES:]):
                        _, parts = box.fetch(number, f"(BODY.PEEK[]<0.{_MAX_BYTES}>)")
                        reply = parse_reply(parts[0][1], sender)
                        if reply and reply.text:
                            replies.append(reply)
                    if replies:
                        found[sender] = replies
        except (OSError, imaplib.IMAP4.error) as exc:
            raise IntegrationError(f"The mailbox could not be read: {type(exc).__name__}") from exc
        return found


def build_inbox(settings: Settings) -> Inbox:
    host = settings.imap_host or (
        settings.smtp_host.replace("smtp.", "imap.", 1)
        if settings.smtp_host.startswith("smtp.")
        else ""
    )
    if host and settings.smtp_user and settings.smtp_password:
        return ImapInbox(host, settings.imap_port, settings.smtp_user, settings.smtp_password)
    return NoInbox()
