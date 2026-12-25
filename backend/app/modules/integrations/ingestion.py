"""Shared ingestion: external records -> REVNEX companies, contacts, leads.

Provider-neutral: it receives ``ExternalRecord`` objects whose ``fields`` use
REVNEX names, and never imports HubSpot or Salesforce code.

For every record, inside its own SAVEPOINT (one bad record never undoes the
others):

1. **Validate** with the same Pydantic schemas the API uses (CompanyCreate,
   ContactCreate, LeadCreate). Missing required fields -> *skipped*. An
   invalid key field (e.g. a malformed email) -> *failed*. An invalid
   optional field (e.g. an unparseable phone number) is left out and counted
   as a warning.
2. **Find the mapping** (connection + object type + external id).
3. **No mapping:** look for a duplicate by a strong identifier only
   (company domain, contact/lead email, never by name). If found, *link* to it
   and only fill its EMPTY fields; otherwise create a new record.
4. **Mapping exists:** three-way merge per managed field. ``synced_values``
   remembers what the integration last wrote. If REVNEX still has that
   value, the user has not edited it and the new external value is applied;
   if it differs, the user changed it and REVNEX keeps the user's value
   (counted as a *conflict*) until both sides hold the same value again.
   A field the CRM did not send, or sent unusable, is left alone; one it sent
   empty is cleared. A record deleted in REVNEX is not re-created. A new
   email / domain that another REVNEX record holds is reported, not applied.
5. Deals / opportunities (Sprint 4A-2) become REVNEX **opportunities**,
   mapped through the same ``external_record_mappings`` table. Only
   opportunities created by THIS connection's sync are ever updated (never a
   manual one, never matched by name). The three-way merge runs per field
   GROUP: status + actual close date, and amount + currency, are kept or
   replaced together, so a user edit can never be half-overwritten. Missing
   fields are left alone, explicitly empty ones are cleared, and an update
   older than the one already applied is ignored (out-of-order protection).
6. **Links** (the company of contacts and deals, Sprint N7-02.1; the contact of
   deals, N7-02.2): a record whose CRM company / contact is not in REVNEX is
   stored WITHOUT it, never with the old (now wrong) one. The CRM id is
   remembered on the mapping, and ``restore_links`` sets the link once that
   record is imported. A link the CRM could not be asked for is left alone.
   Legacy rows staged in ``external_objects`` (Sprint 3) are kept untouched.

Running the same sync twice changes nothing the second time (idempotent):
mappings are unique per external id and unchanged values are not rewritten.
"""

import logging
import re
import uuid
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import and_, func, select
from sqlalchemy.exc import DBAPIError, IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.db.repository import is_data_error, violated_constraint
from app.modules.companies.models import Company
from app.modules.companies.schemas import CompanyCreate
from app.modules.contacts.models import Contact
from app.modules.contacts.schemas import ContactCreate
from app.modules.integrations.models import (
    ExternalRecordMapping,
    IntegrationConnection,
    InternalRecordType,
    SyncObjectType,
)
from app.modules.integrations.providers.base import ExternalRecord, parse_timestamp
from app.modules.intelligence.invalidation import PriorityInvalidation
from app.modules.leads.models import Lead, LeadSource, LeadStatus
from app.modules.leads.schemas import LeadCreate
from app.modules.opportunities.models import Opportunity, OpportunityStatus
from app.modules.signals.detection import detect_opportunity_signals, opportunity_state
from app.modules.signals.rules import ChangeRef
from app.schemas.common import normalize_domain

logger = logging.getLogger(__name__)

MAX_SAMPLE_IDS = 10
# Key in ``ExternalRecordMapping.synced_values`` (not a REVNEX field): the CRM
# id of the company this record belongs to while that company is not in REVNEX.
PENDING_COMPANY = "pending_company_external_id"
PENDING_CONTACT = "pending_contact_external_id"  # the same, for a deal's contact
# How long a deal whose links could not be read is read again by every sync.
# Bounded: a deal HubSpot can never answer for must not hold the cursor forever.
LINK_RETRY_WINDOW = timedelta(hours=24)
RESTORE_BATCH_SIZE = 200


class Outcome(StrEnum):
    CREATED = "created"
    UPDATED = "updated"
    UNCHANGED = "unchanged"
    SKIPPED = "skipped"
    FAILED = "failed"


@dataclass
class IngestionStats:
    """Counts for one sync job, plus a sanitized summary of problems.

    Problems are keyed by reason (e.g. "missing:first_name") with a count and
    a few sample EXTERNAL ids: never field values (they may be personal data).
    """

    fetched: int = 0
    created: int = 0
    updated: int = 0
    unchanged: int = 0
    skipped: int = 0
    failed: int = 0
    conflicts: int = 0
    linked_existing: int = 0
    links_restored: Counter[str] = field(default_factory=Counter)  # by linked type
    reasons: Counter[str] = field(default_factory=Counter)
    samples: dict[str, list[str]] = field(default_factory=dict)
    # Cursor safety: the earliest modification time of a record that failed
    # for a RETRYABLE reason (a database conflict, e.g. a concurrent insert).
    # The sync never moves its cursor past it, so the record is read again.
    retry_from: datetime | None = None
    # A retryable failure without a timestamp: the cursor must not move at all.
    retry_without_timestamp: bool = False

    def retry_later(self, updated_at: datetime | None) -> None:
        if updated_at is None:
            self.retry_without_timestamp = True
        elif self.retry_from is None or updated_at < self.retry_from:
            self.retry_from = updated_at

    def note(self, reason: str, external_id: str) -> None:
        self.reasons[reason] += 1
        ids = self.samples.setdefault(reason, [])
        if len(ids) < MAX_SAMPLE_IDS:
            ids.append(external_id)

    def count(self, outcome: Outcome) -> None:
        setattr(self, outcome.value, getattr(self, outcome.value) + 1)

    def summary(self) -> str | None:
        parts = [
            f"{reason}: {count} (e.g. {', '.join(self.samples.get(reason, []))})"
            for reason, count in self.reasons.most_common(20)
        ]
        if self.conflicts:
            parts.append(f"kept REVNEX edits on {self.conflicts} field(s)")
        if self.linked_existing:
            parts.append(f"linked {self.linked_existing} existing REVNEX record(s)")
        for kind, restored in sorted(self.links_restored.items()):
            if restored:
                parts.append(f"restored {restored} {kind} link(s)")
        return "; ".join(parts)[:4000] or None


# The NUL character, and halves of a UTF-16 pair (JSON can carry both).
_UNSTORABLE = re.compile("[\x00\ud800-\udfff]")
# Only free text is cleaned of them. In an amount, a currency, an email or an id
# the rest would be ANOTHER valid value: those are left to validation.
_FREE_TEXT = {
    "name",  # company, deal
    "first_name",
    "last_name",
    "company_name",  # lead
    "job_title",
    "description",
    "industry",
    "stage",
}

# --- field policies -------------------------------------------------------------------

# Fields the integration manages per internal type (everything else, e.g.
# lifecycle stage, owner, notes, is REVNEX-only and never touched). The company
# and contact links of contacts and deals have their own rule: ``_merge_link``.
MANAGED_FIELDS: dict[SyncObjectType, tuple[str, ...]] = {
    SyncObjectType.COMPANY: (
        "name",
        "domain",
        "website",
        "industry",
        "employee_count",
        "country",
        "description",
    ),
    SyncObjectType.CONTACT: (
        "first_name",
        "last_name",
        "email",
        "phone",
        "job_title",
    ),
    SyncObjectType.LEAD: ("first_name", "last_name", "email", "phone", "job_title", "company_name"),
}
# Invalid values in these may be dropped (warning); anything else fails the record.
_OPTIONAL_DROPPABLE = {
    "website",
    "industry",
    "employee_count",
    "country",
    "description",
    "phone",
    "job_title",
    "company_name",
    "domain",
}
_REQUIRED = {
    SyncObjectType.COMPANY: ("name",),
    SyncObjectType.CONTACT: ("first_name", "last_name"),
    SyncObjectType.LEAD: ("first_name", "last_name"),
}
_SCHEMAS: dict[SyncObjectType, type[BaseModel]] = {
    SyncObjectType.COMPANY: CompanyCreate,
    SyncObjectType.CONTACT: ContactCreate,
    SyncObjectType.LEAD: LeadCreate,
}
_MODELS: dict[SyncObjectType, type[Company] | type[Contact] | type[Lead]] = {
    SyncObjectType.COMPANY: Company,
    SyncObjectType.CONTACT: Contact,
    SyncObjectType.LEAD: Lead,
}
_INTERNAL_TYPES = {
    SyncObjectType.COMPANY: InternalRecordType.COMPANY,
    SyncObjectType.CONTACT: InternalRecordType.CONTACT,
    SyncObjectType.LEAD: InternalRecordType.LEAD,
    SyncObjectType.DEAL: InternalRecordType.OPPORTUNITY,
}
# Opportunity fields the CRM manages, merged in GROUPS: fields that only make
# sense together are kept or replaced together. Owner, description and
# anything else on an opportunity are REVNEX-only and never touched.
_OPPORTUNITY_GROUPS: tuple[tuple[str, ...], ...] = (
    ("name",),
    ("stage",),
    ("pipeline",),
    ("probability",),
    ("expected_close_date",),
    ("status", "actual_close_date"),
    ("amount", "currency"),
)
# Unique per organization: another REVNEX record may already hold the CRM's value.
_UNIQUE_KEYS = {SyncObjectType.COMPANY: "domain", SyncObjectType.CONTACT: "email"}
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_MAX_AMOUNT = Decimal("1e16")  # NUMERIC(18, 2)
_CLOCK_SKEW = timedelta(minutes=5)  # tolerated for CRM creation times
_TEXT_LIMITS = {"name": 200, "stage": 100, "pipeline": 100}


@dataclass(frozen=True, slots=True)
class LinkRule:
    """How records point to a company or a contact."""

    column: str
    pending: str  # key in ``synced_values`` while the CRM's record is missing
    chosen: str  # key in ``synced_values``: what a user picked instead of the CRM's
    model: type[Company] | type[Contact]
    linked_from: tuple[SyncObjectType, ...]


_LINKS = {
    SyncObjectType.COMPANY: LinkRule(
        "company_id",
        PENDING_COMPANY,
        "chosen_company_id",
        Company,
        (SyncObjectType.CONTACT, SyncObjectType.DEAL),
    ),
    SyncObjectType.CONTACT: LinkRule(
        "contact_id", PENDING_CONTACT, "chosen_contact_id", Contact, (SyncObjectType.DEAL,)
    ),
}


@dataclass(frozen=True, slots=True)
class CrmLink:
    """The company or contact a CRM record says it belongs to."""

    kind: SyncObjectType
    external_id: str | None  # None: the CRM says "none"
    internal_id: uuid.UUID | None = None  # None with an external id: unresolved
    deleted_in_revnex: bool = False

    @property
    def unresolved(self) -> bool:
        return self.external_id is not None and self.internal_id is None


@dataclass(frozen=True, slots=True)
class MissingLink:
    """A record that has just been stored without its CRM company / contact."""

    kind: SyncObjectType  # what is missing
    external_id: str  # of the record that waits
    deleted_in_revnex: bool  # else: it was never imported


@dataclass(frozen=True, slots=True)
class TakenValue:
    """A new email / domain that another REVNEX record still holds."""

    value: str
    outcome: Outcome  # how the rest of the record was counted


def _json_value(value: Any) -> Any:
    """Comparable, JSON-storable form of a field value."""
    if isinstance(value, uuid.UUID | Decimal):
        return str(value)
    if isinstance(value, datetime | date):
        return value.isoformat()
    if isinstance(value, StrEnum):
        return value.value
    return value


def _with_scheme(url: str | None) -> str | None:
    if url and "://" not in url:
        return f"https://{url}"
    return url


def _country(value: str | None) -> str | None:
    # REVNEX stores ISO 3166-1 alpha-2 codes; free-text country names (e.g.
    # "United States") are not guessed at.
    if value and len(value.strip()) == 2 and value.strip().isalpha():
        return value.strip().upper()
    return None


class IngestionEngine:
    def __init__(
        self,
        session: AsyncSession,
        connection: IntegrationConnection,
        stats: IngestionStats,
        *,
        actor_user_id: uuid.UUID | None,
    ) -> None:
        self.session = session
        self.connection = connection
        self.organization_id = connection.organization_id
        self.stats = stats
        self.actor_user_id = actor_user_id
        # Records this batch NEWLY stored without a CRM link (one that
        # already waited is not repeated). The caller reports them in the same
        # transaction, so a later failure of the job cannot lose the warning.
        self.missing_links: list[MissingLink] = []
        # (object type, external id) -> value ``settle_taken_values`` tries again.
        self.taken_values: dict[tuple[SyncObjectType, str], TakenValue] = {}
        # Stored priorities (Sprint 4E-3b.3): collected per record, marked ONCE
        # by ``invalidate_priorities`` just before the batch commit - never
        # inside a record's savepoint, so no priority row lock is ever held
        # while a later record takes business-row locks (lock order).
        self.priorities = PriorityInvalidation(self.organization_id)

    # --- public ------------------------------------------------------------------------

    async def invalidate_priorities(self) -> None:
        """Mark everything this batch changed. Call it right before the commit.
        Records whose savepoint rolled back may be included: marking an
        unchanged row only costs a recompute, and records that no longer
        exist are skipped."""
        if self.priorities.pending:
            await self.priorities.apply(self.session)

    async def ingest(self, record: ExternalRecord) -> Outcome:
        """Apply one record. Never raises for bad data: the outcome is counted."""
        self.stats.fetched += 1
        record = self._storable(record)
        if not record.external_id or len(record.external_id) > 255:
            self.stats.note("invalid:external_id", record.external_id[:40] or "?")
            self.stats.count(Outcome.FAILED)
            return Outcome.FAILED
        missing_before = len(self.missing_links)
        try:
            async with self.session.begin_nested():
                if record.object_type is SyncObjectType.DEAL:
                    outcome = await self._apply_opportunity(record)
                else:
                    outcome = await self._apply(record)
        except DBAPIError as exc:
            # The SAVEPOINT rolled back this record only (opportunity AND its
            # mapping together).
            if isinstance(exc, IntegrityError):
                # Typically a concurrent insert of the same external record:
                # retryable, so the cursor is held for it.
                constraint = violated_constraint(exc) or "integrity_error"
                self.stats.note(f"conflict:{constraint}", record.external_id)
                self.stats.retry_later(record.updated_at)
            elif is_data_error(exc):
                # A value the database cannot store. The same value would fail
                # again, so the cursor is not held. The error itself quotes the
                # value: never log it.
                self.stats.note("invalid:refused_by_database", record.external_id)
            else:
                raise  # connection, timeout, deadlock, bug: the job fails and retries
            del self.missing_links[missing_before:]  # rolled back with the record
            self.taken_values.pop((record.object_type, record.external_id), None)
            outcome = Outcome.FAILED
        if outcome not in (Outcome.FAILED, Outcome.SKIPPED):
            self._note_unknown_links(record)
        self.stats.count(outcome)
        return outcome

    def _storable(self, record: ExternalRecord) -> ExternalRecord:
        """Remove characters PostgreSQL cannot store from free text (``_FREE_TEXT``)."""
        fields = dict(record.fields)
        changed = [
            name
            for name in sorted(_FREE_TEXT & fields.keys())
            if isinstance(fields[name], str) and _UNSTORABLE.search(fields[name])
        ]
        for name in changed:
            fields[name] = _UNSTORABLE.sub("", fields[name]).strip()
            if not fields[name]:
                del fields[name]  # nothing usable was sent: not the same as "empty"
        external_id = record.external_id
        if _UNSTORABLE.search(external_id):
            external_id = ""  # an id is never repaired: it could become another record's
        for name in changed:
            self.stats.note(f"removed_characters:{name}", external_id or "?")
        if not changed and external_id == record.external_id:
            return record
        return replace(record, external_id=external_id, fields=fields)

    def _note_unknown_links(self, record: ExternalRecord) -> None:
        for kind in record.unknown_links:
            self.stats.note(f"association_unknown:{kind}", record.external_id)
        if (
            record.retry_links
            and record.updated_at is not None
            and record.updated_at > datetime.now(UTC) - LINK_RETRY_WINDOW
        ):
            self.stats.retry_later(record.updated_at)

    async def settle_taken_values(self) -> None:
        """Call it after the last record of a batch. A record later in the batch
        may have given up the email / domain an earlier one needs. If not, the
        old value stays and the duplicate is reported. It never holds the
        cursor: reading the record again would not change anything."""
        for (object_type, external_id), taken in self.taken_values.items():
            key = _UNIQUE_KEYS[object_type]
            try:
                async with self.session.begin_nested():
                    applied = await self._apply_taken_value(object_type, external_id, key, taken)
            except IntegrityError:
                applied = False  # taken again just now
            if not applied:
                self.stats.note(f"duplicate_value:{key}", external_id)
            elif taken.outcome is Outcome.UNCHANGED:
                self.stats.unchanged -= 1
                self.stats.updated += 1
        self.taken_values.clear()

    async def _apply_taken_value(
        self, object_type: SyncObjectType, external_id: str, key: str, taken: TakenValue
    ) -> bool:
        if await self._find_duplicate(object_type, {key: taken.value}) is not None:
            return False
        mapping = await self._mapping(object_type, external_id)
        target = await self._target(object_type, mapping) if mapping else None
        if mapping is None or target is None:
            return False
        setattr(target, key, taken.value)
        mapping.synced_values = mapping.synced_values | {key: taken.value}
        await self.session.flush()
        self._company_changed(object_type, target.id)
        return True

    # --- CRM records ---------------------------------------------------------------------

    def _candidate(self, record: ExternalRecord) -> dict[str, Any]:
        """The values the CRM sent: absent = not sent, None = sent empty."""
        values = dict(record.fields)
        if record.object_type is SyncObjectType.COMPANY:
            if "website" in values:
                values["website"] = _with_scheme(values["website"])
            if "domain" in values or "website" in values:
                domain = values.get("domain") or values.get("website")
                try:
                    values["domain"] = normalize_domain(domain)
                except ValueError:
                    values["domain"] = domain  # validation drops and reports it
            if values.get("country") is not None:
                # Free text stays as it is: validation drops and reports it.
                values["country"] = _country(values["country"]) or values["country"]
        return values

    def _validate(
        self, record: ExternalRecord, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, Outcome]:
        """Validate with the API's own schema, dropping bad optional fields.

        Returns (values, UPDATED-placeholder) or (None, SKIPPED/FAILED). A
        dropped field is missing from the values (REVNEX keeps what it has); a
        field the CRM sent empty is present as None (cleared)."""
        object_type = record.object_type
        missing = [name for name in _REQUIRED[object_type] if not values.get(name)]
        if missing:
            self.stats.note(f"missing:{','.join(missing)}", record.external_id)
            return None, Outcome.SKIPPED
        schema = _SCHEMAS[object_type]
        payload = {k: v for k, v in values.items() if v is not None and k in schema.model_fields}
        cleared = {k: None for k, v in values.items() if v is None and k in schema.model_fields}
        if object_type is SyncObjectType.LEAD:
            payload["source"] = LeadSource.IMPORT
        for _attempt in range(3):
            try:
                validated = schema.model_validate(payload)
            except ValidationError as exc:
                bad = {str(err["loc"][0]) for err in exc.errors() if err["loc"]}
                droppable = bad & _OPTIONAL_DROPPABLE
                if not bad or bad - droppable:
                    names = ",".join(sorted(bad - droppable or bad)) or "record"
                    self.stats.note(f"invalid:{names}", record.external_id)
                    return None, Outcome.FAILED
                for name in droppable:
                    payload.pop(name, None)
                    self.stats.note(f"dropped_invalid:{name}", record.external_id)
                continue
            dumped = validated.model_dump()
            accepted = {name: dumped.get(name) for name in payload if name in dumped}
            return cleared | accepted, Outcome.UPDATED
        self.stats.note("invalid:record", record.external_id)
        return None, Outcome.FAILED

    async def _mapping(
        self, object_type: SyncObjectType, external_id: str
    ) -> ExternalRecordMapping | None:
        found: ExternalRecordMapping | None = await self.session.scalar(
            select(ExternalRecordMapping).where(
                ExternalRecordMapping.organization_id == self.organization_id,
                ExternalRecordMapping.integration_connection_id == self.connection.id,
                ExternalRecordMapping.object_type == object_type.value,
                ExternalRecordMapping.external_record_id == external_id,
            )
        )
        return found

    async def _crm_link(self, kind: SyncObjectType, record: ExternalRecord) -> CrmLink | None:
        """Where the CRM says this record belongs; None = it did not say."""
        field_name = f"{kind.value}_external_id"
        if field_name not in record.fields:
            return None
        external_id = _text(record.fields[field_name])
        if external_id is None:
            return CrmLink(kind, None)
        if _UNSTORABLE.search(external_id):
            # Not an id, so it names no record: the link stays as it is.
            self.stats.note(f"dropped_invalid:{field_name}", record.external_id)
            return None
        linked_id = await self._resolve_existing(kind, external_id)
        if linked_id is not None:
            return CrmLink(kind, external_id, linked_id)
        mapping = await self._mapping(kind, external_id)
        return CrmLink(kind, external_id, deleted_in_revnex=mapping is not None)

    async def _merge_link(
        self,
        target: Contact | Opportunity,
        synced: dict[str, Any],
        link: CrmLink | None,
        external_id: str,
    ) -> bool:
        """Apply the CRM's company (or contact) link; True if ``target`` changed.

        Updates ``synced`` in place. A link chosen in REVNEX is kept, also when
        the CRM names the same record: unlike a field, it is never handed back
        to the CRM, which could then clear or replace the user's choice. An
        unresolved one clears the link (the old one is known to be wrong) and
        is remembered under the rule's ``pending`` key."""
        if link is None:
            return False
        rule = _LINKS[link.kind]
        current = _json_value(getattr(target, rule.column))
        incoming = _json_value(link.internal_id)
        last_synced = synced.get(rule.column)
        if current is None:
            for linked_id in (last_synced, synced.get(rule.chosen)):
                if linked_id and not await self._exists(rule.model, uuid.UUID(linked_id)):
                    # The linked record (the CRM's or the user's) was deleted in
                    # REVNEX, which emptied this link. Nobody chose "none" for
                    # this record: follow the CRM again.
                    last_synced = None
        if current != last_synced:
            # Chosen in REVNEX (or never managed by the sync): not ours to change.
            synced.pop(rule.pending, None)
            if current is None:
                synced.pop(rule.chosen, None)  # the user removed the link
            elif last_synced is not None:
                synced[rule.chosen] = current
            if current != incoming and rule.column in synced:
                self.stats.conflicts += 1
            return False
        synced.pop(rule.chosen, None)
        if link.unresolved:
            reason = "deleted_in_revnex" if link.deleted_in_revnex else "pending"
            self.stats.note(f"association_{reason}:{link.kind.value}", external_id)
            if synced.get(rule.pending) != link.external_id:
                self.missing_links.append(
                    MissingLink(link.kind, external_id, link.deleted_in_revnex)
                )
            synced[rule.pending] = link.external_id
        else:
            synced.pop(rule.pending, None)
        synced[rule.column] = incoming
        if current == incoming:
            return False
        setattr(target, rule.column, link.internal_id)
        return True

    async def _find_duplicate(
        self, object_type: SyncObjectType, values: dict[str, Any]
    ) -> Company | Contact | Lead | None:
        """Strong identifiers only: never match by a name."""
        model = _MODELS[object_type]
        if object_type is SyncObjectType.COMPANY:
            key, column = values.get("domain"), Company.domain
        elif object_type is SyncObjectType.CONTACT:
            key, column = values.get("email"), Contact.email
        else:
            key, column = values.get("email"), Lead.email
        if not key:
            return None
        found: Company | Contact | Lead | None = await self.session.scalar(
            select(model).where(model.organization_id == self.organization_id, column == key)
        )
        return found

    async def _already_linked(self, object_type: SyncObjectType, internal_id: uuid.UUID) -> bool:
        linked = await self.session.scalar(
            select(ExternalRecordMapping.id).where(
                ExternalRecordMapping.organization_id == self.organization_id,
                ExternalRecordMapping.integration_connection_id == self.connection.id,
                ExternalRecordMapping.internal_record_type == _INTERNAL_TYPES[object_type].value,
                ExternalRecordMapping.internal_record_id == internal_id,
            )
        )
        return linked is not None

    async def _target(
        self, object_type: SyncObjectType, mapping: ExternalRecordMapping
    ) -> Company | Contact | Lead | None:
        model = _MODELS[object_type]
        query = select(model).where(
            model.organization_id == self.organization_id,
            model.id == mapping.internal_record_id,
        )
        if object_type is SyncObjectType.CONTACT:
            # A user editing this contact right now waits for the merge (and
            # the other way round), so neither change is lost. As for deals. The
            # duplicate check may have loaded it before it was locked: read again.
            query = query.with_for_update().execution_options(populate_existing=True)
        target: Company | Contact | Lead | None = await self.session.scalar(query)
        return target

    async def _set_aside_taken_value(
        self,
        object_type: SyncObjectType,
        target: Company | Contact | Lead,
        mapping: ExternalRecordMapping,
        managed: dict[str, Any],
    ) -> str | None:
        """Take a new email / domain out of ``managed`` if another REVNEX record
        holds it: the database would refuse the whole record, on every sync."""
        key = _UNIQUE_KEYS.get(object_type)
        incoming = managed.get(key) if key else None
        if key is None or incoming is None:
            return None
        current = getattr(target, key)
        if incoming == current or current != mapping.synced_values.get(key):
            return None  # nothing new, or edited in REVNEX: ``_merge`` keeps it
        holder = await self._find_duplicate(object_type, managed)
        if holder is None or holder.id == target.id:
            return None
        return str(managed.pop(key))

    async def _apply(self, record: ExternalRecord) -> Outcome:
        object_type = record.object_type
        if object_type not in MANAGED_FIELDS:
            self.stats.note(f"unsupported:{object_type}", record.external_id)
            return Outcome.SKIPPED
        validated, rejection = self._validate(record, self._candidate(record))
        if validated is None:
            return rejection
        managed = {
            name: validated[name] for name in MANAGED_FIELDS[object_type] if name in validated
        }
        link = (
            await self._crm_link(SyncObjectType.COMPANY, record)
            if object_type is SyncObjectType.CONTACT
            else None
        )
        model = _MODELS[object_type]

        mapping = await self._mapping(object_type, record.external_id)
        if mapping is not None:
            target = await self._target(object_type, mapping)
            if target is None:
                # Deleted in REVNEX: respect that, do not re-create it.
                self.stats.note("deleted_in_revnex", record.external_id)
                return Outcome.SKIPPED
            if self._is_stale(record, mapping):
                return Outcome.UNCHANGED
            self.taken_values.pop((object_type, record.external_id), None)  # superseded
            taken = await self._set_aside_taken_value(object_type, target, mapping, managed)
            outcome = self._merge(target, mapping, managed)
            if isinstance(target, Contact) and await self._merge_mapped_link(
                target, mapping, link, record.external_id
            ):
                outcome = Outcome.UPDATED
            if taken is not None:
                self.taken_values[object_type, record.external_id] = TakenValue(taken, outcome)
            if record.updated_at is not None:
                mapping.external_updated_at = record.updated_at
            mapping.last_synced_at = datetime.now(UTC)
            await self.session.flush()
            if outcome is Outcome.UPDATED:
                self._company_changed(object_type, target.id)
            return outcome

        duplicate = await self._find_duplicate(object_type, managed)
        if duplicate is not None:
            if await self._already_linked(object_type, duplicate.id):
                # Two external records claim the same REVNEX record: report it,
                # never merge silently.
                self.stats.note(f"duplicate_in_source:{object_type.value}", record.external_id)
                return Outcome.FAILED
            synced = self._fill_empty(duplicate, managed)
            if isinstance(duplicate, Contact):
                await self._merge_link(duplicate, synced, link, record.external_id)
            self._add_mapping(record, object_type, duplicate.id, synced)
            self.stats.linked_existing += 1
            await self.session.flush()
            self._company_changed(object_type, duplicate.id)
            return Outcome.UPDATED

        create_values = {k: v for k, v in managed.items() if v is not None}
        extra: dict[str, Any] = {"organization_id": self.organization_id}
        if object_type is SyncObjectType.LEAD:
            extra |= {"source": LeadSource.IMPORT.value, "status": LeadStatus.NEW.value}
        new = model(**create_values, **extra, created_by_user_id=self.actor_user_id)
        synced = {k: _json_value(v) for k, v in managed.items() if v is not None}
        if isinstance(new, Contact):
            await self._merge_link(new, synced, link, record.external_id)
        self.session.add(new)
        await self.session.flush()
        self._add_mapping(record, object_type, new.id, synced)
        await self.session.flush()
        self._company_changed(object_type, new.id)
        return Outcome.CREATED

    def _is_stale(self, record: ExternalRecord, mapping: ExternalRecordMapping) -> bool:
        """Out of order: an older version than the one already applied."""
        if (
            record.updated_at is None
            or mapping.external_updated_at is None
            or record.updated_at >= mapping.external_updated_at
        ):
            return False
        self.stats.note("stale_update", record.external_id)
        return True

    def _company_changed(self, object_type: SyncObjectType, internal_id: uuid.UUID) -> None:
        if object_type is SyncObjectType.COMPANY:
            self.priorities.companies(internal_id)

    async def _merge_mapped_link(
        self,
        target: Contact | Opportunity,
        mapping: ExternalRecordMapping,
        link: CrmLink | None,
        external_id: str,
    ) -> bool:
        synced = dict(mapping.synced_values)
        changed = await self._merge_link(target, synced, link, external_id)
        if synced != mapping.synced_values:
            mapping.synced_values = synced
        return changed

    def _merge(
        self,
        target: Company | Contact | Lead,
        mapping: ExternalRecordMapping,
        managed: dict[str, Any],
    ) -> Outcome:
        synced = dict(mapping.synced_values)
        changed = False
        for name, new_value in managed.items():
            current = _json_value(getattr(target, name))
            incoming = _json_value(new_value)
            if name not in synced:
                # Linked or newly managed field: only fill it if REVNEX has nothing.
                if current is None and incoming is not None:
                    setattr(target, name, new_value)
                    synced[name] = incoming
                    changed = True
                continue
            if current != synced[name]:
                if current != incoming:
                    self.stats.conflicts += 1  # edited in REVNEX: keep the user's value
                else:
                    synced[name] = incoming  # both sides agree again: managed from now on
                continue
            if incoming != current:
                setattr(target, name, new_value)
                synced[name] = incoming
                changed = True
        if synced != mapping.synced_values:
            mapping.synced_values = synced
        return Outcome.UPDATED if changed else Outcome.UNCHANGED

    def _fill_empty(
        self, target: Company | Contact | Lead, managed: dict[str, Any]
    ) -> dict[str, Any]:
        synced: dict[str, Any] = {}
        for name, value in managed.items():
            if value is None:
                continue
            current = getattr(target, name)
            if current is None:
                setattr(target, name, value)
                synced[name] = _json_value(value)
            elif _json_value(current) == _json_value(value):
                synced[name] = _json_value(value)  # same value: managed from now on
        return synced

    def _add_mapping(
        self,
        record: ExternalRecord,
        object_type: SyncObjectType,
        internal_id: uuid.UUID,
        synced: dict[str, Any],
    ) -> None:
        self.session.add(
            ExternalRecordMapping(
                organization_id=self.organization_id,
                integration_connection_id=self.connection.id,
                provider=self.connection.provider,
                object_type=object_type.value,
                external_record_id=record.external_id,
                internal_record_type=_INTERNAL_TYPES[object_type].value,
                internal_record_id=internal_id,
                synced_values=synced,
                external_updated_at=record.updated_at,
                last_synced_at=datetime.now(UTC),
            )
        )

    # --- opportunities (CRM deals) ------------------------------------------------------

    async def _apply_opportunity(self, record: ExternalRecord) -> Outcome:
        """One CRM deal -> one CRM-sourced REVNEX opportunity (never a manual one)."""
        incoming = await self._opportunity_incoming(record)
        if incoming is None:
            return Outcome.FAILED
        links = [
            await self._crm_link(SyncObjectType.COMPANY, record),
            await self._crm_link(SyncObjectType.CONTACT, record),
        ]
        # The CRM's own creation time (Sprint 4D-3): kept OUT of the merge
        # groups and synced_values; filled once, never REVNEX's import time.
        created = self._external_created_at(record)
        mapping = await self._mapping(SyncObjectType.DEAL, record.external_id)

        if mapping is None:
            # New external record: always a NEW opportunity. Opportunities have
            # no strong identifier, so nothing is ever matched by name/amount:
            # an existing (e.g. manual) opportunity is never linked or touched.
            if not incoming.get("name"):
                self.stats.note("missing:name", record.external_id)
                return Outcome.SKIPPED
            if "status" not in incoming:
                incoming["status"] = OpportunityStatus.OPEN.value
            incoming.setdefault("actual_close_date", None)
            if "amount" in incoming:
                incoming.setdefault("currency", None)  # stored as unknown, never assumed
            values = {key: value for key, value in incoming.items() if value is not None}
            await self.priorities.watch_currencies(self.session, values.get("currency"))
            opportunity = Opportunity(
                **values,
                organization_id=self.organization_id,
                source=self.connection.provider,
                integration_connection_id=self.connection.id,
                created_by_user_id=self.actor_user_id,
                external_created_at=created,
            )
            synced = {key: _json_value(value) for key, value in incoming.items()}
            for link in links:
                await self._merge_link(opportunity, synced, link, record.external_id)
            self.session.add(opportunity)
            await self.session.flush()
            # Remember every value the sync provided (also explicit empties), so
            # later syncs can tell untouched fields from fields edited in REVNEX.
            self._add_mapping(record, SyncObjectType.DEAL, opportunity.id, synced)
            await self.session.flush()
            # Buying signals (Sprint 4D-3), inside this record's SAVEPOINT.
            # A first import has no "before": only new_opportunity can fire,
            # and only from the CRM's own creation time.
            await detect_opportunity_signals(
                self.session,
                opportunity,
                before=None,
                change=None,
                actor_user_id=self.actor_user_id,
            )
            self.priorities.opportunities(opportunity.id)
            return Outcome.CREATED

        if mapping.internal_record_type != InternalRecordType.OPPORTUNITY.value:
            self.stats.note("mapping_type_mismatch", record.external_id)
            return Outcome.FAILED
        # Row lock (Sprint 4D-3, D13): a CRM merge and a manual edit of the
        # same opportunity are serialized, so neither change is lost and
        # change_revision counts every applied change exactly once.
        target: Opportunity | None = await self.session.scalar(
            select(Opportunity)
            .where(
                Opportunity.organization_id == self.organization_id,
                Opportunity.id == mapping.internal_record_id,
            )
            .with_for_update()
        )
        if target is None:
            # Deleted in REVNEX: respect that, do not re-create it.
            self.stats.note("deleted_in_revnex", record.external_id)
            return Outcome.SKIPPED
        if target.integration_connection_id != self.connection.id or target.source != (
            self.connection.provider
        ):
            # Defense in depth: a mapping must only ever lead to an opportunity
            # this connection created. Never modify anything else.
            self.stats.note("mapping_target_not_crm", record.external_id)
            return Outcome.FAILED
        if self._is_stale(record, mapping):
            return Outcome.UNCHANGED
        before = opportunity_state(target)
        company_before = target.company_id
        self._settle_outcome(mapping, incoming)
        self._settle_currency(target, mapping, record, incoming)
        # Thresholds BEFORE the merge (old and possibly new currency).
        await self.priorities.watch_currencies(
            self.session, target.currency, incoming.get("currency")
        )
        outcome = self._merge_groups(target, mapping, incoming)
        for link in links:
            if await self._merge_mapped_link(target, mapping, link, record.external_id):
                outcome = Outcome.UPDATED
        if outcome is Outcome.UPDATED:
            target.change_revision += 1
        if created is not None:
            if target.external_created_at is None:
                # A later sync supplies the CRM creation time (fill once).
                target.external_created_at = created
                outcome = Outcome.UPDATED
            elif target.external_created_at != created:
                self.stats.note("created_at_conflict_ignored", record.external_id)
        if record.updated_at is not None:
            mapping.external_updated_at = record.updated_at
        mapping.last_synced_at = datetime.now(UTC)
        await self.session.flush()
        if outcome is Outcome.UPDATED:
            # Buying signals (Sprint 4D-3), inside this record's SAVEPOINT. The
            # change is identified by the CRM record version (HubSpot
            # hs_lastmodifieddate / Salesforce SystemModstamp): a replay gives
            # the same key; without a version the transition is skipped.
            skipped = await detect_opportunity_signals(
                self.session,
                target,
                before=before,
                change=ChangeRef(
                    via=self.connection.provider,
                    at=record.updated_at,
                    connection_id=self.connection.id,
                    external_id=record.external_id,
                    version=record.updated_at,
                ),
                actor_user_id=self.actor_user_id,
            )
            for reason in skipped:
                self.stats.note(f"signal_skipped:{reason.value}", record.external_id)
            self.priorities.companies(company_before).opportunities(target.id)
        return outcome

    def _external_created_at(self, record: ExternalRecord) -> datetime | None:
        """The CRM creation time, or None (absent, empty, unparseable or in
        the future - the latter two are counted, with the record id only)."""
        raw = record.fields.get("created_at")
        if raw is None or raw == "":
            return None
        parsed = parse_timestamp(raw)
        if parsed is None or parsed > datetime.now(UTC) + _CLOCK_SKEW:
            self.stats.note("dropped_invalid:created_at", record.external_id)
            return None
        return parsed

    @staticmethod
    def _settle_outcome(mapping: ExternalRecordMapping, incoming: dict[str, Any]) -> None:
        """The CRM did not give a usable close date or outcome: keep what it
        said before. A closed deal keeps its close date, and is never re-opened
        because the outcome flags do not decide."""
        synced = mapping.synced_values
        if "status" not in incoming:
            if synced.get("status") in (OpportunityStatus.WON.value, OpportunityStatus.LOST.value):
                # The one CRM close date is this deal's ACTUAL date, not an expected one.
                incoming.pop("expected_close_date", None)
        elif "actual_close_date" not in incoming:
            known = synced.get("actual_close_date")
            incoming["actual_close_date"] = date.fromisoformat(known) if known else None

    def _settle_currency(
        self,
        target: Opportunity,
        mapping: ExternalRecordMapping,
        record: ExternalRecord,
        incoming: dict[str, Any],
    ) -> None:
        """An amount arrived without a usable currency.

        The CRM never gave one: it stays unknown (a currency filled in by a
        user then labels the amount, see ``_merge_groups``). But if the CRM did
        give one before, or gives an INVALID one while REVNEX has a currency,
        the known amount and currency are kept: a new amount is never paired
        with a currency the CRM did not confirm."""
        if "amount" not in incoming or "currency" in incoming:
            return
        known = mapping.synced_values.get("currency")
        invalid = _text(record.fields.get("currency")) is not None
        if incoming["amount"] is None:
            incoming["currency"] = known  # no amount: nothing to mislabel
            return
        if known is None and not (invalid and target.currency is not None):
            incoming["currency"] = None
            return
        if _json_value(incoming["amount"]) != mapping.synced_values.get("amount"):
            reason = "currency_invalid" if invalid else "currency_missing"
            self.stats.note(f"amount_kept:{reason}", record.external_id)
        del incoming["amount"]

    def _merge_groups(
        self, target: Opportunity, mapping: ExternalRecordMapping, incoming: dict[str, Any]
    ) -> Outcome:
        """Three-way merge per field GROUP (see module docstring).

        For each group the CRM sent: if REVNEX still holds what the sync last
        wrote, apply the CRM value; if a user changed any field of the group,
        keep the whole group and count one conflict, until both sides hold the
        same values again.

        One exception: a user who changed ONLY the currency labelled the CRM's
        amount, they did not replace it. Amount changes still arrive while the
        CRM agrees with that currency, or has never named one. A CRM currency
        that contradicts the user's is remembered (``synced``), so a later
        amount without a currency is not taken for the user's currency."""
        synced = dict(mapping.synced_values)
        changed = False
        for group in _OPPORTUNITY_GROUPS:
            if not all(name in incoming for name in group):
                continue  # not provided by the CRM this time: leave it alone
            current = tuple(_json_value(getattr(target, name)) for name in group)
            new = tuple(_json_value(incoming[name]) for name in group)
            if not all(name in synced for name in group):
                # Never written by the sync (e.g. a property the CRM did not send):
                # fill it only if REVNEX has nothing there.
                if all(value is None for value in current) and new != current:
                    for name in group:
                        setattr(target, name, incoming[name])
                    changed = True
                if all(value is None for value in current) or new == current:
                    synced.update(zip(group, new, strict=True))
                continue
            last_synced = tuple(synced[name] for name in group)
            if (
                group == ("amount", "currency")
                and current[0] == last_synced[0]
                and current[1] is not None
                and (new[1] == current[1] or (new[1] is None and last_synced[1] is None))
            ):
                if new[0] != current[0]:
                    target.amount = incoming["amount"]
                    changed = True
                synced.update(zip(group, new, strict=True))
                continue
            if current != last_synced:
                if current != new:
                    self.stats.conflicts += 1  # edited in REVNEX: keep the user's values
                    if group == ("amount", "currency") and last_synced[1] is None:
                        synced["currency"] = new[1]  # what the CRM says, see above
                else:
                    synced.update(zip(group, new, strict=True))  # both sides agree again
                continue
            if new != current:
                for name in group:
                    setattr(target, name, incoming[name])
                synced.update(zip(group, new, strict=True))
                changed = True
        if synced != mapping.synced_values:
            mapping.synced_values = synced
        return Outcome.UPDATED if changed else Outcome.UNCHANGED

    async def _opportunity_incoming(self, record: ExternalRecord) -> dict[str, Any] | None:
        """Neutral deal fields -> opportunity columns, with presence semantics.

        Only fields the provider actually sent appear in the result (absent =
        leave REVNEX alone). Problems are counted with external ids only.
        Returns None when the record cannot be used at all."""
        fields = record.fields
        ext = record.external_id
        out: dict[str, Any] = {}

        for name, limit in _TEXT_LIMITS.items():
            if name in fields:
                text_value = _text(fields[name])
                if text_value is not None and len(text_value) > limit:
                    self.stats.note(f"truncated:{name}", ext)
                    text_value = text_value[:limit].rstrip()
                if name == "name" and text_value is None:
                    continue  # a name cannot be cleared: leave it as it is
                out[name] = text_value

        # Amount + currency (a group). Exact Decimal; a currency is never assumed.
        if "amount" in fields:
            try:
                amount_value = _decimal(fields["amount"])
            except ValueError:
                self.stats.note("dropped_invalid:amount", ext)
            else:
                if amount_value is not None and (
                    amount_value < 0
                    or amount_value >= _MAX_AMOUNT
                    or amount_value != amount_value.quantize(Decimal("0.01"))
                ):
                    self.stats.note("dropped_invalid:amount", ext)
                else:
                    currency = _text(fields.get("currency"))
                    if currency is not None:
                        currency = currency.upper()
                        if not _CURRENCY.match(currency):
                            self.stats.note("dropped_invalid:currency", ext)
                            currency = None
                    if amount_value is not None and currency is None:
                        # Kept, but excluded from every revenue total.
                        self.stats.note("currency_unknown", ext)
                    out["amount"] = (
                        amount_value.quantize(Decimal("0.01")) if amount_value is not None else None
                    )
                    if currency is not None:
                        out["currency"] = currency  # absent = unknown, see _settle_currency

        if "probability" in fields:
            try:
                probability = _decimal(fields["probability"])
                if probability is not None and not Decimal(0) <= probability <= Decimal(100):
                    raise ValueError("probability out of range")
            except ValueError:
                self.stats.note("dropped_invalid:probability", ext)
            else:
                out["probability"] = (
                    probability.quantize(Decimal("0.01")) if probability is not None else None
                )
        else:
            # The provider has no probability of a known scale: stored as NULL.
            self.stats.note("probability_unknown", ext)

        status = _outcome(fields)
        if status is None:
            # Absent = unknown: a new deal starts open, an existing one keeps
            # its status (see _settle_outcome).
            self.stats.note("outcome_unknown", ext)

        close_date: date | None = None
        close_date_known = False
        if "close_date" in fields:
            try:
                close_date = _date(fields["close_date"])
                close_date_known = True
            except ValueError:
                self.stats.note("dropped_invalid:close_date", ext)
        # One CRM close date: expected while open, actual once closed.
        if status is not None:
            out["status"] = status
            if status == OpportunityStatus.OPEN.value:
                out["actual_close_date"] = None
                if close_date_known:
                    out["expected_close_date"] = close_date
            elif close_date_known:
                out["actual_close_date"] = close_date  # absent = unknown, see _settle_outcome
        elif close_date_known:
            out["expected_close_date"] = close_date

        # Company and contact links are merged separately (``_merge_link``).
        return out

    async def _resolve_existing(self, kind: SyncObjectType, external_id: str) -> uuid.UUID | None:
        """External company/contact id -> REVNEX id, only through THIS
        connection's mappings, and only if the record still exists in this
        organization (never created as a side effect)."""
        mapping = await self._mapping(kind, external_id)
        if mapping is None:
            return None
        model: type[Company] | type[Contact] = (
            Company if kind is SyncObjectType.COMPANY else Contact
        )
        exists = await self._exists(model, mapping.internal_record_id)
        return mapping.internal_record_id if exists else None

    async def _exists(self, model: type[Company] | type[Contact], record_id: uuid.UUID) -> bool:
        found = await self.session.scalar(
            select(model.id).where(
                model.organization_id == self.organization_id, model.id == record_id
            )
        )
        return found is not None

    # --- restoring links --------------------------------------------------------------------

    async def restore_links(
        self, kind: SyncObjectType, after: uuid.UUID | None = None
    ) -> uuid.UUID | None:
        """One batch of records of THIS connection that wait for a company (or
        contact) which now exists. Call it after records of ``kind`` were synced.

        Returns where the next batch starts, or None when done. Idempotent: a
        restored record no longer waits. One that fails is reported, keeps
        waiting and never stops the others."""
        rule = _LINKS[kind]
        waiting = aliased(ExternalRecordMapping)
        wanted = aliased(ExternalRecordMapping)
        query = (
            select(waiting.id, waiting.external_record_id)
            .join(
                wanted,
                and_(
                    wanted.organization_id == waiting.organization_id,
                    wanted.integration_connection_id == waiting.integration_connection_id,
                    wanted.object_type == kind.value,
                    wanted.external_record_id
                    == func.jsonb_extract_path_text(waiting.synced_values, rule.pending),
                ),
            )
            .join(
                rule.model,
                and_(
                    rule.model.organization_id == wanted.organization_id,
                    rule.model.id == wanted.internal_record_id,
                ),
            )
            .where(
                waiting.organization_id == self.organization_id,
                waiting.integration_connection_id == self.connection.id,
                waiting.object_type.in_([linked.value for linked in rule.linked_from]),
            )
            .order_by(waiting.id)
            .limit(RESTORE_BATCH_SIZE)
        )
        if after is not None:
            query = query.where(waiting.id > after)
        rows = list(await self.session.execute(query))
        for mapping_id, external_id in rows:
            try:
                async with self.session.begin_nested():
                    restored = await self._restore_link(kind, mapping_id)
            except Exception as exc:
                if isinstance(exc, DBAPIError) and exc.connection_invalidated:
                    raise  # no connection left to continue with
                # Its SAVEPOINT rolled back, so it still waits: the next sync tries again.
                logger.warning(
                    "CRM link not restored",
                    extra={"link": kind.value, "error_type": type(exc).__name__},
                )
                self.stats.note(f"link_restore_failed:{kind.value}", external_id)
                continue
            self.stats.links_restored[kind.value] += restored
        return rows[-1][0] if len(rows) == RESTORE_BATCH_SIZE else None

    async def _restore_link(self, kind: SyncObjectType, mapping_id: uuid.UUID) -> bool:
        rule = _LINKS[kind]
        mapping: ExternalRecordMapping | None = await self.session.scalar(
            select(ExternalRecordMapping).where(
                ExternalRecordMapping.organization_id == self.organization_id,
                ExternalRecordMapping.integration_connection_id == self.connection.id,
                ExternalRecordMapping.id == mapping_id,
            )
        )
        external_id = mapping.synced_values.get(rule.pending) if mapping else None
        if mapping is None or external_id is None:
            return False
        linked_id = await self._resolve_existing(kind, external_id)
        if linked_id is None:
            return False
        model: type[Contact] | type[Opportunity] = (
            Opportunity if mapping.object_type == SyncObjectType.DEAL.value else Contact
        )
        target: Contact | Opportunity | None = await self.session.scalar(
            select(model)
            .where(
                model.organization_id == self.organization_id,
                model.id == mapping.internal_record_id,
            )
            .with_for_update()
        )
        # Restore only what the sync itself left empty: never a link chosen in
        # REVNEX, never an opportunity this connection did not create.
        restorable = (
            target is not None
            and getattr(target, rule.column) is None
            and mapping.synced_values.get(rule.column) is None
            and (
                isinstance(target, Contact)
                or target.integration_connection_id == self.connection.id
            )
        )
        synced = dict(mapping.synced_values)
        synced.pop(rule.pending)
        if target is None or not restorable:
            mapping.synced_values = synced
            return False
        setattr(target, rule.column, linked_id)
        mapping.synced_values = synced | {rule.column: str(linked_id)}
        if isinstance(target, Opportunity):
            target.change_revision += 1
        await self.session.flush()
        if isinstance(target, Opportunity) and kind is SyncObjectType.COMPANY:
            # Signals belong to a company, so a new deal is only detected now.
            # (The contact is no input of signals or priorities.)
            await detect_opportunity_signals(
                self.session, target, before=None, change=None, actor_user_id=self.actor_user_id
            )
            self.priorities.opportunities(target.id)
        return True


# --- parsing helpers for raw provider values ---------------------------------------------


def _text(value: Any) -> str | None:
    if value is None:
        return None
    text_value = str(value).strip()
    return text_value or None


def _decimal(value: Any) -> Decimal | None:
    """Exact Decimal (never via float); None for empty; ValueError for garbage."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, bool | float):
        # Providers must pass Decimals or strings: a float may already be inexact.
        raise ValueError("not an exact number")
    try:
        parsed = Decimal(str(value).strip())
    except InvalidOperation as exc:
        raise ValueError("not a number") from exc
    if not parsed.is_finite():
        raise ValueError("not a finite number")
    return parsed


def _bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    return None


def _outcome(fields: dict[str, Any]) -> str | None:
    """open / won / lost from the CRM's outcome flags; None = cannot tell.

    Stage names are never used to infer an outcome."""
    is_won = _bool(fields.get("is_won"))
    is_lost = _bool(fields.get("is_lost"))
    is_closed = _bool(fields.get("is_closed"))
    if is_won is True:
        return OpportunityStatus.WON.value
    if is_lost is True or (is_closed is True and is_won is False):
        return OpportunityStatus.LOST.value
    if is_closed is False or (is_won is False and is_lost is False):
        return OpportunityStatus.OPEN.value
    return None


def _date(value: Any) -> date | None:
    """ISO date, ISO datetime (date part, UTC) or epoch milliseconds; None for
    empty; ValueError for garbage."""
    if value is None or (isinstance(value, str) and not value.strip()):
        return None
    if isinstance(value, datetime):
        return value.astimezone(UTC).date()
    if isinstance(value, date):
        return value
    text_value = str(value).strip()
    try:
        if text_value.isdigit():
            return datetime.fromtimestamp(int(text_value) / 1000, tz=UTC).date()
        if len(text_value) == 10:
            return date.fromisoformat(text_value)
        parsed = datetime.fromisoformat(text_value.replace("Z", "+00:00"))
    except (ValueError, OverflowError) as exc:
        raise ValueError("not a date") from exc
    return parsed.astimezone(UTC).date() if parsed.tzinfo else parsed.date()
