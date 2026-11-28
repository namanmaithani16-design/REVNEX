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
5. Deals / opportunities have no REVNEX model yet: they are *staged* in
   ``external_objects`` (allow-listed fields only).

Running the same sync twice changes nothing the second time (idempotent):
mappings are unique per external id and unchanged values are not rewritten.
"""

import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from decimal import Decimal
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
    ExternalObject,
    ExternalRecordMapping,
    IntegrationConnection,
    InternalRecordType,
    SyncObjectType,
)
from app.modules.integrations.providers.base import ExternalRecord
from app.modules.leads.models import Lead, LeadSource, LeadStatus
from app.modules.leads.schemas import LeadCreate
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
}
_DEAL_FIELDS = (
    "amount",
    "currency",
    "stage",
    "pipeline",
    "close_date",
    "probability",
    "is_closed",
    "is_won",
    "company_external_id",
)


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

    # --- public ------------------------------------------------------------------------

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
                    outcome = await self._stage(record)
                else:
                    outcome = await self._apply(record)
        except IntegrityError as exc:
            constraint = violated_constraint(exc) or "integrity_error"
            self.stats.note(f"conflict:{constraint}", record.external_id)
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
        return Outcome.CREATED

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

    # --- staged objects (deals / opportunities) ----------------------------------------

    async def _stage(self, record: ExternalRecord) -> Outcome:
        name = record.fields.get("name")
        data = {key: _json_value(record.fields.get(key)) for key in _DEAL_FIELDS}
        company_internal = await self._resolve_company(record.fields.get("company_external_id"))
        data["company_id"] = str(company_internal) if company_internal else None
        data = {k: v for k, v in data.items() if v is not None}
        link_known = "company_external_id" in record.fields
        existing: ExternalObject | None = await self.session.scalar(
            select(ExternalObject).where(
                ExternalObject.organization_id == self.organization_id,
                ExternalObject.integration_connection_id == self.connection.id,
                ExternalObject.object_type == record.object_type.value,
                ExternalObject.external_record_id == record.external_id,
            )
        )
        now = datetime.now(UTC)
        if existing is not None and not link_known:
            # This fetch could not tell us the company (e.g. HubSpot search):
            # keep the link we already know instead of erasing it.
            for key in ("company_external_id", "company_id"):
                if key in existing.data and key not in data:
                    data[key] = existing.data[key]
        if existing is None:
            self.session.add(
                ExternalObject(
                    organization_id=self.organization_id,
                    integration_connection_id=self.connection.id,
                    provider=self.connection.provider,
                    object_type=record.object_type.value,
                    external_record_id=record.external_id,
                    name=(str(name)[:255] if name else None),
                    data=data,
                    external_updated_at=record.updated_at,
                    last_synced_at=now,
                )
            )
            await self.session.flush()
            return Outcome.CREATED
        existing.last_synced_at = now
        if existing.data == data and existing.name == (str(name)[:255] if name else None):
            return Outcome.UNCHANGED
        existing.data = data
        existing.name = str(name)[:255] if name else None
        existing.external_updated_at = record.updated_at
        await self.session.flush()
        return Outcome.UPDATED
