"""Incoming provider webhooks: verify, de-duplicate, route, queue.

HubSpot (verified, see https://developers.hubspot.com/docs/api/webhooks/validating-requests):
* ``X-HubSpot-Signature-v3`` = base64(HMAC-SHA256(app client secret,
  method + uri + body + timestamp)); ``X-HubSpot-Request-Timestamp`` must be
  within 5 minutes (replay protection); compared in constant time.
* HubSpot does not guarantee that ``eventId`` is unique, and may deliver one
  notification more than once. A duplicate is the same notification, apart from
  its ``attemptNumber``: see ``_hubspot_event_key``.
* The body is a JSON array of events with ``eventId``, ``portalId``,
  ``subscriptionType`` (e.g. ``contact.propertyChange``), ``objectId``...

Routing never trusts an organization id from the payload: the *verified*
provider account id (``portalId``) is looked up through the narrow database
function ``revnex_route_webhook`` to find the connection(s) and their
organizations. Each event is then stored per connection (unique per event
id -> a replayed or duplicated event is ignored) and processed by the worker,
which turns it into a coalesced incremental sync of that object type. An event
that arrives while such a sync is RUNNING stays ``received`` until that sync is
over (it may already have read past the record); the sweeper hands it out again.

Salesforce (Outbound Messages, sent by a Flow / workflow rule as a SOAP 1.1
POST). They carry no signature, so REVNEX does not rely on the message to
authenticate itself. Instead:

* **Secret endpoint URL.** Each connection gets its own random 256-bit
  secret in the URL (``/webhooks/salesforce/<secret>``), shown once to an
  admin. Only its SHA-256 hash is stored; it is looked up through the narrow
  ``revnex_route_salesforce_webhook`` function (identifiers only). The
  request log redacts the secret (``app/core/middleware.py``).
* **Organization check.** ``OrganizationId`` in the message must be the
  Salesforce org this connection was authorized for.
* **Signal only.** The message is never ingested: it only names which object
  type changed. The worker then runs a normal incremental sync with
  REVNEX's own OAuth credentials, so a forged or altered message can at most
  cause one extra sync and can never inject data.
* **Replay / duplicates.** Each ``Notification/Id`` is stored once per
  connection (unique key); Salesforce re-delivers until it gets ``Ack``.
* **Never stored or logged:** the ``SessionId`` element and field values.
* **XML safety:** bodies with a DTD/entity declaration are refused before
  parsing (no entity expansion, no external entities).

Change Data Capture (Pub/Sub API) is a long-lived gRPC subscription, not an
HTTP webhook; it is not used. See docs/integrations.md.
"""

import base64
import hashlib
import hmac
import json
import logging
import re
import time
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from urllib.parse import unquote
from xml.etree import ElementTree

from sqlalchemy import select, text, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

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
    SyncJob,
    SyncObjectType,
    SyncStatus,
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


def _hubspot_event_key(event_id: object, item: dict[str, Any]) -> str:
    """``eventId`` plus a hash of everything but the delivery attempt.

    Two different changes with one ``eventId`` are kept apart. If a repeated
    delivery ever differs in more than its attempt number, the cost is one
    extra sync; dropping a real change would cost data."""
    same = {name: value for name, value in item.items() if name != "attemptNumber"}
    canonical = json.dumps(same, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return f"{str(event_id)[:180]}:{hashlib.sha256(canonical).hexdigest()}"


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
                event_id=_hubspot_event_key(event_id, item),
                account_id=str(portal_id)[:255],
                subscription_type=subscription[:100],
                object_type=_HUBSPOT_OBJECTS.get(prefix),
                payload_hash=hashlib.sha256(canonical).hexdigest(),
            )
        )
    return events


# --- Salesforce Outbound Messages ----------------------------------------------------------

SOAP_ENVELOPE_NS = "http://schemas.xmlsoap.org/soap/envelope/"
SALESFORCE_OUTBOUND_NS = "http://soap.sforce.com/2005/09/outbound"
_XSI_TYPE = "{http://www.w3.org/2001/XMLSchema-instance}type"
MAX_SALESFORCE_NOTIFICATIONS = 100
# Salesforce record/org ids: 15 case-sensitive characters, or 18 with a checksum suffix.
_SALESFORCE_ID = re.compile(r"^[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?$")
_SALESFORCE_OBJECTS = {
    "Account": SyncObjectType.COMPANY,
    "Contact": SyncObjectType.CONTACT,
    "Lead": SyncObjectType.LEAD,
    "Opportunity": SyncObjectType.DEAL,
}
_DECLARATION = re.compile(rb"<!\s*(DOCTYPE|ENTITY)", re.IGNORECASE)
# Endpoint secrets are secrets.token_urlsafe(32): 43 URL-safe characters.
ENDPOINT_SECRET_PATTERN = re.compile(r"^[A-Za-z0-9_-]{43}$")

SALESFORCE_ACK = (
    '<?xml version="1.0" encoding="UTF-8"?>'
    f'<soapenv:Envelope xmlns:soapenv="{SOAP_ENVELOPE_NS}">'
    "<soapenv:Body>"
    f'<notificationsResponse xmlns="{SALESFORCE_OUTBOUND_NS}">'
    "<Ack>true</Ack></notificationsResponse>"
    "</soapenv:Body></soapenv:Envelope>"
)


@dataclass(frozen=True, slots=True)
class SalesforceMessage:
    organization_id: str
    events: list[ParsedEvent]


def same_salesforce_id(a: str, b: str) -> bool:
    """15- and 18-character forms of one id share their first 15 characters."""
    return len(a) >= 15 and len(b) >= 15 and a[:15] == b[:15]


def _text(element: ElementTree.Element, name: str) -> str:
    child = element.find(f"{{{SALESFORCE_OUTBOUND_NS}}}{name}")
    return (child.text or "").strip() if child is not None else ""


def parse_salesforce_outbound(body: bytes) -> SalesforceMessage:
    """Validate the SOAP structure and extract (notification id, object type).

    Raises ValueError with a short reason (never echoing the body)."""
    if _DECLARATION.search(body):
        raise ValueError("DTD or entity declarations are not allowed")
    try:
        root = ElementTree.fromstring(body)  # noqa: S314 - DTDs refused above
    except ElementTree.ParseError as exc:
        raise ValueError("not well-formed XML") from exc
    if root.tag != f"{{{SOAP_ENVELOPE_NS}}}Envelope":
        raise ValueError("not a SOAP envelope")
    soap_body = root.find(f"{{{SOAP_ENVELOPE_NS}}}Body")
    notifications = (
        soap_body.find(f"{{{SALESFORCE_OUTBOUND_NS}}}notifications")
        if soap_body is not None
        else None
    )
    if notifications is None:
        raise ValueError("no outbound-message notifications element")
    organization_id = _text(notifications, "OrganizationId")
    if not _SALESFORCE_ID.match(organization_id):
        raise ValueError("missing or invalid OrganizationId")
    items = notifications.findall(f"{{{SALESFORCE_OUTBOUND_NS}}}Notification")
    if not items or len(items) > MAX_SALESFORCE_NOTIFICATIONS:
        raise ValueError("expected 1-100 notifications")
    events: list[ParsedEvent] = []
    for item in items:
        notification_id = _text(item, "Id")
        sobject = item.find(f"{{{SALESFORCE_OUTBOUND_NS}}}sObject")
        if not _SALESFORCE_ID.match(notification_id) or sobject is None:
            raise ValueError("notification without a valid Id or sObject")
        sobject_type = (sobject.get(_XSI_TYPE) or "").rsplit(":", 1)[-1]
        record_id = next(
            ((c.text or "").strip() for c in sobject if c.tag.rsplit("}", 1)[-1] == "Id"), ""
        )
        if not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,79}", sobject_type) or not (
            _SALESFORCE_ID.match(record_id)
        ):
            raise ValueError("sObject without a valid type or Id")
        # Hash identifiers only: field values are never kept.
        canonical = json.dumps(
            [organization_id, notification_id, sobject_type, record_id], separators=(",", ":")
        ).encode("utf-8")
        events.append(
            ParsedEvent(
                event_id=notification_id,
                account_id=organization_id,
                subscription_type=f"outbound.{sobject_type}"[:100],
                object_type=_SALESFORCE_OBJECTS.get(sobject_type),
                payload_hash=hashlib.sha256(canonical).hexdigest(),
            )
        )
    return SalesforceMessage(organization_id=organization_id, events=events)


def endpoint_secret_hash(secret: str) -> str:
    return hashlib.sha256(secret.encode("utf-8")).hexdigest()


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


async def route_salesforce_endpoint(database: Database, secret: str) -> tuple[Route, str] | None:
    """Endpoint secret -> (connection route, its Salesforce org id), or None.
    Only active Salesforce connections with this endpoint enabled match."""
    if not ENDPOINT_SECRET_PATTERN.match(secret):
        return None
    async with database.session_factory() as session:
        row = (
            await session.execute(
                text(
                    "SELECT connection_id, organization_id, external_account_id "
                    "FROM public.revnex_route_salesforce_webhook(:h)"
                ),
                {"h": endpoint_secret_hash(secret)},
            )
        ).first()
    return (Route(row[0], row[1]), str(row[2])) if row is not None else None


async def store_events(
    database: Database,
    runtime: IntegrationRuntime,
    provider: str,
    events: list[ParsedEvent],
    *,
    route: Route | None = None,
) -> dict[str, int]:
    """Record each event under each matching connection, then queue processing.

    ``route``: the connection is already known (Salesforce: from the endpoint
    secret), so events are not routed by account id."""
    counts = {"accepted": 0, "duplicates": 0, "unrouted": 0}
    routes_cache: dict[str, list[Route]] = {}
    for event in events:
        if route is not None:
            routes = [route]
        else:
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


async def _covered(session: AsyncSession, event: WebhookEvent) -> bool:
    """Will a sync that starts AFTER this event read the change?

    Yes if the active job has not started yet. While it is running: only if an
    earlier event of the same kind is waiting too. That one queues the next
    sync, so a burst of notifications leaves one waiting event, not thousands.
    An event another worker is handling right now does not count (SKIP LOCKED):
    it may already be tied to the running sync."""
    pending = await session.scalar(
        select(SyncJob.id).where(
            SyncJob.organization_id == event.organization_id,
            SyncJob.integration_connection_id == event.integration_connection_id,
            SyncJob.object_type == event.object_type,
            SyncJob.status == SyncStatus.PENDING.value,
        )
    )
    if pending is not None:
        return True
    earlier = await session.scalar(
        select(WebhookEvent.id)
        .where(
            WebhookEvent.organization_id == event.organization_id,
            WebhookEvent.integration_connection_id == event.integration_connection_id,
            WebhookEvent.object_type == event.object_type,
            WebhookEvent.processing_status == WebhookStatus.RECEIVED.value,
            tuple_(WebhookEvent.received_at, WebhookEvent.id) < tuple_(event.received_at, event.id),
        )
        .order_by(WebhookEvent.received_at, WebhookEvent.id)
        .limit(1)
        .with_for_update(skip_locked=True)
    )
    return earlier is not None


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
        if not result.created and not await _covered(session, event):
            # Nothing is stored: the event stays "received" and the sweeper
            # publishes it again until the running sync is over.
            await session.rollback()
            return "deferred"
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
