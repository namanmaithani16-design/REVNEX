"""Outgoing email abstraction.

No real email provider is connected yet, and REVNEX never pretends otherwise:

* ``DisabledEmailSender`` — sends nothing and reports ``delivered=False``.
  A warning is logged *without* the recipient or the message body.
* ``DevOutboxEmailSender`` — development/test only (enforced in config). Keeps
  the last messages in memory so a developer can open the password-reset link
  from ``GET /api/v1/dev/outbox``. Message bodies are never logged.

A real provider (SMTP, SES, ...) will implement the same ``EmailSender``
protocol in a later sprint.
"""

import logging
from collections import deque
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal, Protocol

from fastapi import Request

from app.core.config import Settings

logger = logging.getLogger(__name__)

EmailDelivery = Literal["disabled", "dev_outbox"]


@dataclass(frozen=True, slots=True)
class EmailMessage:
    to: str
    subject: str
    body: str
    created_at: datetime = field(default_factory=lambda: datetime.now(UTC))


class EmailSender(Protocol):
    delivery: EmailDelivery

    async def send(self, message: EmailMessage) -> bool:
        """Returns True only if the message was actually handed over."""
        ...


class DisabledEmailSender:
    delivery: EmailDelivery = "disabled"

    async def send(self, message: EmailMessage) -> bool:
        logger.warning(
            "Email delivery is not configured; message NOT sent",
            extra={"email_subject": message.subject},
        )
        return False


class DevOutboxEmailSender:
    delivery: EmailDelivery = "dev_outbox"

    def __init__(self, max_messages: int = 50) -> None:
        self.messages: deque[EmailMessage] = deque(maxlen=max_messages)

    async def send(self, message: EmailMessage) -> bool:
        self.messages.appendleft(message)
        logger.info(
            "Email stored in the development outbox", extra={"email_subject": message.subject}
        )
        return True


def build_email_sender(settings: Settings) -> EmailSender:
    if settings.email_backend == "dev_outbox":
        return DevOutboxEmailSender()
    return DisabledEmailSender()


def get_email_sender(request: Request) -> EmailSender:
    sender: EmailSender = request.app.state.email_sender
    return sender
