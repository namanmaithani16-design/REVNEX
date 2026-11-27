"""Development-only helpers.

This router is mounted ONLY when ``EMAIL_BACKEND=dev_outbox``, which config
validation refuses outside development/test. It lets a developer read the
emails REVNEX would have sent (e.g. password-reset links) without a real
email provider. It must never exist in staging or production.
"""

from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel

from app.core.email import DevOutboxEmailSender, EmailSender, get_email_sender

router = APIRouter(prefix="/dev", tags=["development only"])


class OutboxMessage(BaseModel):
    to: str
    subject: str
    body: str
    created_at: datetime


@router.get(
    "/outbox",
    response_model=list[OutboxMessage],
    summary="Emails captured by the development outbox (newest first)",
)
async def outbox(sender: Annotated[EmailSender, Depends(get_email_sender)]) -> list[OutboxMessage]:
    if not isinstance(sender, DevOutboxEmailSender):
        return []
    return [
        OutboxMessage(to=m.to, subject=m.subject, body=m.body, created_at=m.created_at)
        for m in sender.messages
    ]
