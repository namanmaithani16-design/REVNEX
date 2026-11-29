"""Recording and reading audit events.

``record_event`` only *adds* the row to the caller's session, so the event is
committed in the same transaction as the action it describes: if the action
rolls back, so does its audit event.
"""

import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.logging import request_id_ctx
from app.modules.audit.models import AuditEvent

# Metadata keys that must never be written to the audit log.
_FORBIDDEN_KEYS = ("password", "token", "secret", "hash", "authorization", "cookie")


class AuditEventType(StrEnum):
    USER_REGISTERED = "user.registered"
    LOGIN_SUCCEEDED = "auth.login_succeeded"
    LOGIN_FAILED = "auth.login_failed"
    LOGIN_THROTTLED = "auth.login_throttled"
    LOGOUT = "auth.logout"
    SESSION_REVOKED = "auth.session_revoked"
    OTHER_SESSIONS_REVOKED = "auth.other_sessions_revoked"
    REFRESH_TOKEN_REUSE = "auth.refresh_token_reuse_detected"  # noqa: S105 - event name
    PASSWORD_RESET_REQUESTED = "auth.password_reset_requested"  # noqa: S105
    PASSWORD_RESET_COMPLETED = "auth.password_reset_completed"  # noqa: S105
    PASSWORD_CHANGED = "auth.password_changed"  # noqa: S105
    ORGANIZATION_CREATED = "organization.created"
    ORGANIZATION_UPDATED = "organization.updated"
    MEMBER_INVITED = "membership.invited"
    MEMBER_JOINED = "membership.joined"
    MEMBERSHIP_UPDATED = "membership.updated"
    MEMBER_ROLE_CHANGED = "membership.role_changed"
    MEMBER_REMOVED = "membership.removed"
    COMPANY_CREATED = "company.created"
    COMPANY_UPDATED = "company.updated"
    COMPANY_DELETED = "company.deleted"
    CONTACT_CREATED = "contact.created"
    CONTACT_UPDATED = "contact.updated"
    CONTACT_DELETED = "contact.deleted"
    LEAD_CREATED = "lead.created"
    LEAD_UPDATED = "lead.updated"
    LEAD_DELETED = "lead.deleted"
    LEAD_CONVERTED = "lead.converted"
    OPPORTUNITY_CREATED = "opportunity.created"
    OPPORTUNITY_UPDATED = "opportunity.updated"
    OPPORTUNITY_DELETED = "opportunity.deleted"
    ACTIVITY_CREATED = "activity.created"
    ACTIVITY_UPDATED = "activity.updated"
    ACTIVITY_DELETED = "activity.deleted"
    SIGNAL_CREATED = "signal.created"
    SIGNAL_DISMISSED = "signal.dismissed"
    SIGNAL_RESOLVED = "signal.resolved"
    SIGNAL_REACTIVATED = "signal.reactivated"
    INTEGRATION_CONNECT_STARTED = "integration.connect_started"
    INTEGRATION_CONNECTED = "integration.connected"
    INTEGRATION_UPDATED = "integration.updated"
    INTEGRATION_DISCONNECTED = "integration.disconnected"
    INTEGRATION_SYNC_REQUESTED = "integration.sync_requested"
    INTEGRATION_WEBHOOK_ENDPOINT_CREATED = "integration.webhook_endpoint_created"
    INTEGRATION_WEBHOOK_ENDPOINT_DISABLED = "integration.webhook_endpoint_disabled"


def _check_metadata(metadata: dict[str, Any]) -> dict[str, Any]:
    for key in metadata:
        if any(word in key.lower() for word in _FORBIDDEN_KEYS):
            raise ValueError(f"Refusing to write sensitive key {key!r} to the audit log")
    return metadata


def record_event(
    session: AsyncSession,
    event_type: AuditEventType,
    *,
    actor_user_id: uuid.UUID | None,
    organization_id: uuid.UUID | None = None,
    resource_type: str | None = None,
    resource_id: uuid.UUID | None = None,
    metadata: dict[str, Any] | None = None,
) -> AuditEvent:
    event = AuditEvent(
        organization_id=organization_id,
        actor_user_id=actor_user_id,
        event_type=event_type.value,
        resource_type=resource_type,
        resource_id=resource_id,
        request_id=request_id_ctx.get(),
        event_metadata=_check_metadata(dict(metadata or {})),
    )
    session.add(event)
    return event


async def list_events(
    session: AsyncSession, organization_id: uuid.UUID, *, limit: int, offset: int
) -> tuple[list[AuditEvent], int]:
    scoped = select(AuditEvent).where(AuditEvent.organization_id == organization_id)
    total = await session.scalar(select(func.count()).select_from(scoped.subquery()))
    rows = await session.scalars(
        scoped.order_by(AuditEvent.created_at.desc(), AuditEvent.id.desc())
        .limit(limit)
        .offset(offset)
    )
    return list(rows), int(total or 0)
