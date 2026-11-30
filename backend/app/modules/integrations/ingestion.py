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
   (counted as a *conflict*). A record deleted in REVNEX is not re-created.
5. Deals / opportunities (Sprint 4A-2) become REVNEX **opportunities**,
   mapped through the same ``external_record_mappings`` table. Only
   opportunities created by THIS connection's sync are ever updated (never a
   manual one, never matched by name). The three-way merge runs per field
   GROUP: status + actual close date, and amount + currency, are kept or
   replaced together, so a user edit can never be half-overwritten. Missing
   fields are left alone, explicitly empty ones are cleared, and an update
   older than the one already applied is ignored (out-of-order protection).
   Legacy rows staged in ``external_objects`` (Sprint 3) are kept untouched.

Running the same sync twice changes nothing the second time (idempotent):
mappings are unique per external id and unchanged values are not rewritten.
"""

import re
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ValidationError
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.repository import violated_constraint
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

MAX_SAMPLE_IDS = 10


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
        return "; ".join(parts)[:4000] or None


# --- field policies -------------------------------------------------------------------

# Fields the integration manages per internal type (everything else, e.g.
# lifecycle stage, owner, notes, is REVNEX-only and never touched).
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
        "company_id",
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
    ("company_id",),
    ("contact_id",),
)
_CURRENCY = re.compile(r"^[A-Z]{3}$")
_MAX_AMOUNT = Decimal("1e16")  # NUMERIC(18, 2)
_CLOCK_SKEW = timedelta(minutes=5)  # tolerated for CRM creation times
_TEXT_LIMITS = {"name": 200, "stage": 100, "pipeline": 100}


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
        if not record.external_id or len(record.external_id) > 255:
            self.stats.note("invalid:external_id", record.external_id[:40] or "?")
            self.stats.count(Outcome.FAILED)
            return Outcome.FAILED
        try:
            async with self.session.begin_nested():
                if record.object_type is SyncObjectType.DEAL:
                    outcome = await self._apply_opportunity(record)
                else:
                    outcome = await self._apply(record)
        except IntegrityError as exc:
            # The SAVEPOINT rolled back this record only (opportunity AND its
            # mapping together). Typically a concurrent insert of the same
            # external record: retryable, so the cursor is held for it.
            constraint = violated_constraint(exc) or "integrity_error"
            self.stats.note(f"conflict:{constraint}", record.external_id)
            self.stats.retry_later(record.updated_at)
            outcome = Outcome.FAILED
        self.stats.count(outcome)
        return outcome

    # --- CRM records ---------------------------------------------------------------------

    def _candidate(self, record: ExternalRecord) -> dict[str, Any]:
        values = dict(record.fields)
        if record.object_type is SyncObjectType.COMPANY:
            values["website"] = _with_scheme(values.get("website"))
            domain = values.get("domain") or values.get("website")
            values["domain"] = normalize_domain(domain) if domain else None
            values["country"] = _country(values.get("country"))
        return {k: v for k, v in values.items() if v is not None}

    def _validate(
        self, record: ExternalRecord, values: dict[str, Any]
    ) -> tuple[dict[str, Any] | None, Outcome]:
        """Validate with the API's own schema, dropping bad optional fields.

        Returns (values, UPDATED-placeholder) or (None, SKIPPED/FAILED)."""
        object_type = record.object_type
        missing = [name for name in _REQUIRED[object_type] if not values.get(name)]
        if missing:
            self.stats.note(f"missing:{','.join(missing)}", record.external_id)
            return None, Outcome.SKIPPED
        schema = _SCHEMAS[object_type]
        payload = {k: v for k, v in values.items() if k in schema.model_fields}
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
            return {name: dumped.get(name) for name in payload if name in dumped}, Outcome.UPDATED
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

    async def _resolve_company(self, external_company_id: str | None) -> uuid.UUID | None:
        if not external_company_id:
            return None
        mapping = await self._mapping(SyncObjectType.COMPANY, external_company_id)
        return mapping.internal_record_id if mapping else None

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

    async def _apply(self, record: ExternalRecord) -> Outcome:
        object_type = record.object_type
        if object_type not in MANAGED_FIELDS:
            self.stats.note(f"unsupported:{object_type}", record.external_id)
            return Outcome.SKIPPED
        values = self._candidate(record)
        if object_type is SyncObjectType.CONTACT:
            company_id = await self._resolve_company(values.pop("company_external_id", None))
            if company_id is not None:
                values["company_id"] = company_id
        validated, rejection = self._validate(record, values)
        if validated is None:
            return rejection
        managed = {name: validated.get(name) for name in MANAGED_FIELDS[object_type]}
        model = _MODELS[object_type]

        mapping = await self._mapping(object_type, record.external_id)
        if mapping is not None:
            target: Company | Contact | Lead | None = await self.session.scalar(
                select(model).where(
                    model.organization_id == self.organization_id,
                    model.id == mapping.internal_record_id,
                )
            )
            if target is None:
                # Deleted in REVNEX: respect that, do not re-create it.
                self.stats.note("deleted_in_revnex", record.external_id)
                return Outcome.SKIPPED
            outcome = self._merge(target, mapping, managed)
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
        self.session.add(new)
        await self.session.flush()
        self._add_mapping(
            record,
            object_type,
            new.id,
            {k: _json_value(v) for k, v in managed.items() if v is not None},
        )
        await self.session.flush()
        self._company_changed(object_type, new.id)
        return Outcome.CREATED

    def _company_changed(self, object_type: SyncObjectType, internal_id: uuid.UUID) -> None:
        if object_type is SyncObjectType.COMPANY:
            self.priorities.companies(internal_id)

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
                incoming["actual_close_date"] = None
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
            self.session.add(opportunity)
            await self.session.flush()
            # Remember every value the sync provided (also explicit empties), so
            # later syncs can tell untouched fields from fields edited in REVNEX.
            self._add_mapping(
                record,
                SyncObjectType.DEAL,
                opportunity.id,
                {key: _json_value(value) for key, value in incoming.items()},
            )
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
        if (
            record.updated_at is not None
            and mapping.external_updated_at is not None
            and record.updated_at < mapping.external_updated_at
        ):
            # Out of order: an older version than the one already applied.
            self.stats.note("stale_update", record.external_id)
            return Outcome.UNCHANGED
        before = opportunity_state(target)
        company_before = target.company_id
        # Thresholds BEFORE the merge (old and possibly new currency).
        await self.priorities.watch_currencies(
            self.session, target.currency, incoming.get("currency")
        )
        outcome = self._merge_groups(target, mapping, incoming)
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

    def _merge_groups(
        self, target: Opportunity, mapping: ExternalRecordMapping, incoming: dict[str, Any]
    ) -> Outcome:
        """Three-way merge per field GROUP (see module docstring).

        For each group the CRM sent: if REVNEX still holds what the sync last
        wrote, apply the CRM value; if a user changed any field of the group,
        keep the whole group and count one conflict."""
        synced = dict(mapping.synced_values)
        changed = False
        for group in _OPPORTUNITY_GROUPS:
            if not all(name in incoming for name in group):
                continue  # not provided by the CRM this time: leave it alone
            current = tuple(_json_value(getattr(target, name)) for name in group)
            new = tuple(_json_value(incoming[name]) for name in group)
            if not all(name in synced for name in group):
                # Never written by the sync (e.g. a company link resolved later):
                # fill it only if REVNEX has nothing there.
                if all(value is None for value in current) and new != current:
                    for name in group:
                        setattr(target, name, incoming[name])
                    changed = True
                if all(value is None for value in current) or new == current:
                    synced.update(zip(group, new, strict=True))
                continue
            last_synced = tuple(synced[name] for name in group)
            if current != last_synced:
                if current != new:
                    self.stats.conflicts += 1  # edited in REVNEX: keep the user's values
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
                    out["currency"] = currency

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
        if status is None and any(key in fields for key in ("is_won", "is_lost", "is_closed")):
            self.stats.note("outcome_unknown", ext)
            status = OpportunityStatus.OPEN.value
        elif status is None:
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
            else:
                out["actual_close_date"] = close_date if close_date_known else None
        elif close_date_known:
            out["expected_close_date"] = close_date

        for external_key, column, kind in (
            ("company_external_id", "company_id", SyncObjectType.COMPANY),
            ("contact_external_id", "contact_id", SyncObjectType.CONTACT),
        ):
            if external_key not in fields:
                continue
            external_value = _text(fields[external_key])
            if external_value is None:
                out[column] = None  # the CRM says: no association
                continue
            internal = await self._resolve_existing(kind, external_value)
            if internal is None:
                # Not imported (yet): leave the link alone; a later sync fills it.
                self.stats.note(f"association_pending:{kind.value}", ext)
            else:
                out[column] = internal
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
        found = await self.session.scalar(
            select(model.id).where(
                model.organization_id == self.organization_id,
                model.id == mapping.internal_record_id,
            )
        )
        return found if isinstance(found, uuid.UUID) else None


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
