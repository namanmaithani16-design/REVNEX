"""Incoming provider webhooks: verify, de-duplicate, route, queue.

HubSpot (verified, see https://developers.hubspot.com/docs/api/webhooks/validating-requests):
* ``X-HubSpot-Signature-v3`` = base64(HMAC-SHA256(app client secret,
  method + uri + body + timestamp)); ``X-HubSpot-Request-Timestamp`` must be
  within 5 minutes (replay protection); compared in constant time.
* The body is a JSON array of events with ``eventId``, ``portalId``,
  ``subscriptionType`` (e.g. ``contact.propertyChange``), ``objectId``...

Routing never trusts an organization id from the payload: the *verified*
provider account id (``portalId``) is looked up through the narrow database
function ``revnex_route_webhook`` to find the connection(s) and their
organizations. Each event is then stored per connection (unique per event
id -> a replayed or duplicated event is ignored) and processed by the worker,
which turns it into a coalesced incremental sync of that object type.

Salesforce: Salesforce does not send HMAC-signed webhooks for record changes
(its Outbound Messages are unsigned SOAP calls; Change Data Capture uses the
Pub/Sub API, a long-lived gRPC subscription). REVNEX therefore does NOT
accept Salesforce webhooks; Salesforce changes arrive through scheduled or
manual incremental syncs. See docs/integrations.md.
"""

import base64
import hashlib
import hmac
import json
import logging
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from urllib.parse import unquote

from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError

from app.db.session import Database
from app.db.tenancy import set_current_organization
from app.modules.integrations.jobs import (
    IntegrationRuntime,
    create_sync_jobs,
    publish_jobs,
    record_integration_event,
)
from app.modules.integrations.models import (
    ConnectionStatus,
    IntegrationConnection,
    SyncObjectType,
    SyncTrigger,
    SyncType,
    WebhookEvent,
    WebhookStatus,
)
from app.modules.integrations.queue import WorkKind

logger = logging.getLogger(__name__)

MAX_TIMESTAMP_AGE_SECONDS = 300
MAX_EVENTS_PER_REQUEST = 1000

# HubSpot decodes these percent-encodings in the URI before signing.
_HUBSPOT_DECODED = (
    "%3A",
    "%2F",
    "%3F",
    "%40",
    "%21",
    "%24",
    "%27",
    "%28",
    "%29",
    "%2A",
    "%2C",
    "%3B",
)

_HUBSPOT_OBJECTS = {
    "company": SyncObjectType.COMPANY,
    "contact": SyncObjectType.CONTACT,
    "deal": SyncObjectType.DEAL,
}


class WebhookRejectedError(Exception):
    """Signature missing/invalid or too old: answer 401 and do nothing."""


def _hubspot_uri(uri: str) -> str:
    for encoded in _HUBSPOT_DECODED:
        uri = uri.replace(encoded, unquote(encoded)).replace(encoded.lower(), unquote(encoded))
    return uri


def hubspot_signature(
    client_secret: str, method: str, uri: str, body: bytes, timestamp: str
) -> str:
    source = method.upper() + _hubspot_uri(uri) + body.decode("utf-8") + timestamp
    digest = hmac.new(
        client_secret.encode("utf-8"), source.encode("utf-8"), hashlib.sha256
    ).digest()
    return base64.b64encode(digest).decode("ascii")


def verify_hubspot_request(
    *,
    client_secret: str,
    method: str,
    uri: str,
    body: bytes,
    signature: str | None,
    timestamp: str | None,
    now_ms: int | None = None,
) -> None:
    if not signature or not timestamp or not timestamp.isdigit():
        raise WebhookRejectedError("missing signature headers")
    now = now_ms if now_ms is not None else int(time.time() * 1000)
    if abs(now - int(timestamp)) > MAX_TIMESTAMP_AGE_SECONDS * 1000:
        raise WebhookRejectedError("stale timestamp")
    expected = hubspot_signature(client_secret, method, uri, body, timestamp)
    if not hmac.compare_digest(
        expected.encode("ascii"), signature.strip().encode("ascii", "ignore")
    ):
        raise WebhookRejectedError("bad signature")


@dataclass(frozen=True, slots=True)
class ParsedEvent:
    event_id: str
    account_id: str
    subscription_type: str
    object_type: SyncObjectType | None
    payload_hash: str


def parse_hubspot_events(body: bytes) -> list[ParsedEvent]:
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise ValueError("Webhook body is not JSON") from exc
    if not isinstance(data, list) or len(data) > MAX_EVENTS_PER_REQUEST:
        raise ValueError("Webhook body must be a JSON array of events")
    events: list[ParsedEvent] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        event_id, portal_id = item.get("eventId"), item.get("portalId")
        subscription = str(item.get("subscriptionType") or "")
        if event_id in (None, "") or portal_id in (None, ""):
            continue
        prefix = subscription.split(".", 1)[0]
        canonical = json.dumps(item, sort_keys=True, separators=(",", ":")).encode("utf-8")
        events.append(
            ParsedEvent(
                event_id=str(event_id)[:255],
                account_id=str(portal_id)[:255],
                subscription_type=subscription[:100],
                object_type=_HUBSPOT_OBJECTS.get(prefix),
                payload_hash=hashlib.sha256(canonical).hexdigest(),
            )
        )
    return events


@dataclass(frozen=True, slots=True)
class Route:
    connection_id: uuid.UUID
    organization_id: uuid.UUID


async def route_account(database: Database, provider: str, account_id: str) -> list[Route]:
    """Verified provider account -> connection(s). The SECURITY DEFINER function
    returns only these two ids, nothing else, for active connections."""
    async with database.session_factory() as session:
        rows = await session.execute(
            text("SELECT connection_id, organization_id FROM public.revnex_route_webhook(:p, :a)"),
            {"p": provider, "a": account_id},
        )
        return [Route(row[0], row[1]) for row in rows]


async def store_events(
    database: Database,
    runtime: IntegrationRuntime,
    provider: str,
    events: list[ParsedEvent],
) -> dict[str, int]:
    """Record each event under each matching connection, then queue processing."""
    counts = {"accepted": 0, "duplicates": 0, "unrouted": 0}
    routes_cache: dict[str, list[Route]] = {}
    for event in events:
        if event.account_id not in routes_cache:
            routes_cache[event.account_id] = await route_account(
                database, provider, event.account_id
            )
        routes = routes_cache[event.account_id]
        if not routes:
            counts["unrouted"] += 1
            continue
        for route in routes:
            async with database.session_factory() as session:
                await set_current_organization(session, route.organization_id)
                row = WebhookEvent(
                    organization_id=route.organization_id,
                    integration_connection_id=route.connection_id,
                    provider=provider,
                    external_event_id=event.event_id,
                    subscription_type=event.subscription_type or None,
                    object_type=event.object_type.value if event.object_type else None,
                    payload_hash=event.payload_hash,
                    processing_status=WebhookStatus.RECEIVED.value,
                )
                session.add(row)
                try:
                    await session.commit()
                except IntegrityError:
                    await session.rollback()
                    counts["duplicates"] += 1  # replayed / retried delivery
                    continue
                counts["accepted"] += 1
                if runtime.queue is not None:
                    await runtime.queue.publish(
                        WorkKind.WEBHOOK_EVENT, route.organization_id, row.id
                    )
    return counts


async def process_webhook_event(
    database: Database,
    runtime: IntegrationRuntime,
    organization_id: uuid.UUID,
    event_id: uuid.UUID,
) -> str:
    """Worker side: turn a stored event into a (coalesced) incremental sync."""
    async with database.session_factory() as session:
        await set_current_organization(session, organization_id)
        event = await session.scalar(
            select(WebhookEvent)
            .where(WebhookEvent.organization_id == organization_id, WebhookEvent.id == event_id)
            .with_for_update(skip_locked=True)
        )
        if event is None:
            return "not_found"
        if event.processing_status != WebhookStatus.RECEIVED.value:
            return "already_processed"
        connection: IntegrationConnection | None = await session.scalar(
            select(IntegrationConnection).where(
                IntegrationConnection.organization_id == organization_id,
                IntegrationConnection.id == event.integration_connection_id,
            )
        )
        event.processed_at = datetime.now(UTC)
        if (
            connection is None
            or connection.status
            not in (ConnectionStatus.CONNECTED.value, ConnectionStatus.ERROR.value)
            or event.object_type is None
        ):
            event.processing_status = WebhookStatus.IGNORED.value
            await session.commit()
            return "ignored"
        provider = runtime.registry.get(connection.provider)
        object_type = SyncObjectType(event.object_type)
        if object_type not in provider.supported_objects:
            event.processing_status = WebhookStatus.IGNORED.value
            await session.commit()
            return "ignored"
        result = await create_sync_jobs(
            session,
            connection,
            [object_type],
            sync_type=SyncType.INCREMENTAL,
            trigger=SyncTrigger.WEBHOOK,
            requested_by_user_id=None,
            max_attempts=runtime.settings.sync_max_attempts,
        )
        event.processing_status = WebhookStatus.PROCESSED.value
        if result.created:
            record_integration_event(
                session,
                connection,
                "webhook.sync_queued",
                f"Change notification queued a {object_type.value} sync",
                metadata={"subscription_type": event.subscription_type or ""},
            )
        await session.commit()
        await publish_jobs(session, runtime.queue, result.created)
        return "processed" if result.created else "coalesced"
