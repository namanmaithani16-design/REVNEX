"""N7-02.1: safe merge and link rules of the CRM ingestion engine.

The real ``IngestionEngine`` runs against ``FakeSession``, a small in-memory
stand-in for PostgreSQL that applies the queries' own ``column == value``
filters (so a query without its organization filter would find other tenants'
rows here too), enforces the contact / deal -> company foreign key and rolls
back savepoints. The query that finds waiting records is a real join: it is
covered in tests/integration/test_crm_opportunities.py.
"""

import copy
import uuid
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy.dialects import postgresql
from sqlalchemy.exc import IntegrityError

from app.core.exceptions import AppError
from app.modules.companies.models import Company
from app.modules.contacts.models import Contact
from app.modules.integrations import ingestion
from app.modules.integrations import sync as sync_module
from app.modules.integrations.ingestion import PENDING_COMPANY, IngestionEngine, IngestionStats
from app.modules.integrations.models import (
    ExternalRecordMapping,
    IntegrationConnection,
    IntegrationEvent,
    SyncCursor,
    SyncJob,
    SyncObjectType,
)
from app.modules.integrations.providers import hubspot, salesforce
from app.modules.integrations.providers.base import (
    ExternalRecord,
    ProviderError,
    ProviderErrorCode,
    RecordPage,
)
from app.modules.intelligence.invalidation import PriorityInvalidation
from app.modules.opportunities import service as opportunity_service
from app.modules.opportunities.models import Opportunity
from app.modules.opportunities.schemas import OpportunityUpdate

T0 = datetime(2026, 12, 1, 9, tzinfo=UTC)
PHONE = "+1 415 555 2671"


class FakeSession:
    def __init__(self) -> None:
        self.rows: list[Any] = []
        self.statements: list[Any] = []

    def add(self, row: Any) -> None:
        self.rows.append(row)

    def of(self, model: type[Any]) -> list[Any]:
        return [row for row in self.rows if isinstance(row, model)]

    async def scalar(self, statement: Any) -> Any:
        described = statement.column_descriptions[0]
        for row in self.of(described["entity"]):
            if all(
                getattr(row, clause.left.key) == clause.right.value
                for clause in statement.whereclause.clauses
            ):
                return row if described["expr"] is described["entity"] else row.id
        return None

    async def scalars(self, statement: Any) -> list[Any]:
        self.statements.append(statement)
        return []

    async def flush(self) -> None:
        companies = {(c.organization_id, c.id) for c in self.of(Company)}
        for row in self.rows:
            if row.id is None:
                row.id = uuid.uuid4()
            if isinstance(row, Opportunity) and row.change_revision is None:
                row.change_revision = 0
            if (
                isinstance(row, Contact | Opportunity)
                and row.company_id is not None
                and (row.organization_id, row.company_id) not in companies
            ):
                raise IntegrityError("INSERT", {}, Exception("company foreign key"))

    def snapshot(self) -> Callable[[], None]:
        """Returns a function that puts every row back as it is now."""
        rows = list(self.rows)
        saved = [
            {
                c.key: copy.deepcopy(getattr(r, c.key))
                for c in r.__table__.columns
                if c.key != "metadata"
            }
            for r in rows
        ]

        def restore() -> None:
            self.rows = list(rows)
            for row, values in zip(rows, saved, strict=True):
                for key, value in values.items():
                    setattr(row, key, value)

        return restore

    @asynccontextmanager
    async def begin_nested(self) -> AsyncIterator[None]:
        rollback = self.snapshot()
        try:
            yield
            await self.flush()
        except BaseException:
            rollback()
            raise

    # A session of one transaction, for the sync loop: without a successful
    # commit() everything is rolled back when the block ends.
    commit_error: Exception | None = None

    async def __aenter__(self) -> "FakeSession":
        self._rollback = self.snapshot()
        return self

    async def __aexit__(self, *_: object) -> None:
        self._rollback()

    async def commit(self) -> None:
        if self.commit_error is not None:
            error, self.commit_error = self.commit_error, None
            raise error
        await self.flush()
        self._rollback = self.snapshot()


class Crm:
    """One CRM connection of one organization, on a (shared) fake database."""

    def __init__(self, session: FakeSession | None = None, org: uuid.UUID | None = None) -> None:
        self.session = session or FakeSession()
        self.org = org or uuid.uuid4()
        self.connection = IntegrationConnection(
            id=uuid.uuid4(), organization_id=self.org, provider="hubspot"
        )
        self.stats = IngestionStats()

    def engine(self) -> IngestionEngine:
        self.stats = IngestionStats()
        self.last = IngestionEngine(
            self.session,  # type: ignore[arg-type]
            self.connection,
            self.stats,
            actor_user_id=None,
        )
        return self.last

    async def send(
        self, kind: SyncObjectType, external_id: str, at: datetime = T0, **fields: Any
    ) -> str:
        outcome = await self.engine().ingest(ExternalRecord(kind, external_id, at, fields))
        return outcome.value

    async def company(self, external_id: str, **fields: Any) -> str:
        return await self.send(
            SyncObjectType.COMPANY, external_id, **{"name": f"Company {external_id}", **fields}
        )

    async def contact(self, company: str | None = None, at: datetime = T0, **fields: Any) -> str:
        values = {
            "first_name": "Ada",
            "last_name": "Lovelace",
            "email": "ada@example.com",
            "phone": PHONE,
            "company_external_id": company,
        }
        return await self.send(SyncObjectType.CONTACT, "p1", at, **(values | fields))

    async def deal(self, at: datetime = T0, **fields: Any) -> str:
        values = {"name": "Deal", "is_won": "false", "is_lost": "false"}
        return await self.send(SyncObjectType.DEAL, "d1", at, **(values | fields))

    def mapping(self, kind: SyncObjectType, external_id: str) -> ExternalRecordMapping:
        found: ExternalRecordMapping = next(
            m
            for m in self.session.of(ExternalRecordMapping)
            if m.integration_connection_id == self.connection.id
            and (m.object_type, m.external_record_id) == (kind.value, external_id)
        )
        return found

    def row(self, kind: SyncObjectType, external_id: str) -> Any:
        wanted = self.mapping(kind, external_id).internal_record_id
        return next(r for r in self.session.rows if r.id == wanted)

    def delete_company(self, external_id: str) -> None:
        """What DELETE /companies/{id} does: unlink, delete, keep the mapping."""
        company = self.row(SyncObjectType.COMPANY, external_id)
        for row in self.session.rows:
            if isinstance(row, Contact | Opportunity) and row.company_id == company.id:
                row.company_id = None
        self.session.rows.remove(company)

    async def restore(self, kind: SyncObjectType, external_id: str) -> bool:
        engine = self.engine()
        return await engine._restore_company_link(self.mapping(kind, external_id).id)


KINDS = pytest.mark.parametrize("kind", [SyncObjectType.CONTACT, SyncObjectType.DEAL])


async def _put(crm: Crm, kind: SyncObjectType, company: str | None, minutes: int = 0) -> str:
    if kind is SyncObjectType.CONTACT:
        return await crm.contact(company, T0 + timedelta(minutes=minutes))
    return await crm.deal(T0 + timedelta(minutes=minutes), company_external_id=company)


def _id(kind: SyncObjectType) -> str:
    return "p1" if kind is SyncObjectType.CONTACT else "d1"


@pytest.fixture
def detected(monkeypatch: pytest.MonkeyPatch) -> list[Any]:
    """Signals and thresholds need PostgreSQL: recorded / skipped here."""
    calls: list[Any] = []

    async def detect(_session: Any, opportunity: Opportunity, **_: Any) -> list[Any]:
        calls.append(opportunity.company_id)
        return []

    async def nothing(*_: Any) -> None:
        return None

    for module in (ingestion, opportunity_service):
        monkeypatch.setattr(module, "detect_opportunity_signals", detect)
    monkeypatch.setattr(PriorityInvalidation, "watch_currencies", nothing)
    return calls


@pytest.fixture
def crm(detected: list[Any]) -> Crm:
    return Crm()


# --- company links -----------------------------------------------------------------------


@KINDS
async def test_a_company_deleted_in_revnex_does_not_block_its_records(
    crm: Crm, kind: SyncObjectType
) -> None:
    # Before: the contact failed on the foreign key as "retryable" on every
    # sync, so the contact cursor never moved again.
    await crm.company("A")
    crm.delete_company("A")
    assert await _put(crm, kind, "A") == "created"
    assert crm.stats.retry_from is None and not crm.stats.retry_without_timestamp
    assert crm.row(kind, _id(kind)).company_id is None
    assert crm.stats.reasons["association_deleted_in_revnex:company"] == 1


@KINDS
async def test_moving_to_an_unknown_company_clears_the_link_and_reports_it(
    crm: Crm, kind: SyncObjectType
) -> None:
    await crm.company("A")
    await _put(crm, kind, "A")
    assert crm.row(kind, _id(kind)).company_id == crm.row(SyncObjectType.COMPANY, "A").id
    assert await _put(crm, kind, "B", 1) == "updated"
    assert crm.row(kind, _id(kind)).company_id is None  # not the old, wrong company
    assert crm.mapping(kind, _id(kind)).synced_values[PENDING_COMPANY] == "B"
    assert [m.external_id for m in crm.last.missing_links] == [_id(kind)]
    assert "association_pending:company: 1" in (crm.stats.summary() or "")
    # Reading it again changes nothing and does not warn again.
    assert await _put(crm, kind, "B", 1) == "unchanged"
    assert crm.last.missing_links == []


@KINDS
async def test_records_that_arrive_before_their_company_are_linked_later(
    crm: Crm, kind: SyncObjectType, detected: list[Any]
) -> None:
    await _put(crm, kind, "B")
    assert not await crm.restore(kind, _id(kind))  # still unknown: keeps waiting
    assert PENDING_COMPANY in crm.mapping(kind, _id(kind)).synced_values
    await crm.company("B")
    company = crm.row(SyncObjectType.COMPANY, "B").id
    detected.clear()
    assert await crm.restore(kind, _id(kind))
    record = crm.row(kind, _id(kind))
    assert record.company_id == company
    synced = crm.mapping(kind, _id(kind)).synced_values
    assert synced["company_id"] == str(company) and PENDING_COMPANY not in synced
    if kind is SyncObjectType.DEAL:
        assert record.change_revision == 1 and detected == [company]
    assert not await crm.restore(kind, _id(kind))  # idempotent
    assert await _put(crm, kind, "B") == "unchanged"


@KINDS
async def test_a_company_chosen_in_revnex_is_never_replaced(crm: Crm, kind: SyncObjectType) -> None:
    await crm.company("A")
    await crm.company("mine")
    mine = crm.row(SyncObjectType.COMPANY, "mine").id
    await _put(crm, kind, "A")
    crm.row(kind, _id(kind)).company_id = mine
    await _put(crm, kind, "B", 1)  # unknown company
    assert crm.row(kind, _id(kind)).company_id == mine and crm.stats.conflicts == 1
    assert PENDING_COMPANY not in crm.mapping(kind, _id(kind)).synced_values
    assert crm.last.missing_links == []


@KINDS
async def test_a_company_chosen_while_waiting_wins(crm: Crm, kind: SyncObjectType) -> None:
    await crm.company("mine")
    mine = crm.row(SyncObjectType.COMPANY, "mine").id
    await _put(crm, kind, "B")
    crm.row(kind, _id(kind)).company_id = mine
    await crm.company("B")
    assert not await crm.restore(kind, _id(kind))
    assert crm.row(kind, _id(kind)).company_id == mine
    assert PENDING_COMPANY not in crm.mapping(kind, _id(kind)).synced_values


@KINDS
async def test_deleting_a_company_does_not_detach_its_records_from_the_crm(
    crm: Crm, kind: SyncObjectType
) -> None:
    await crm.company("A")
    await crm.company("B")
    await _put(crm, kind, "A")
    crm.delete_company("A")
    await _put(crm, kind, "B", 1)  # moved in the CRM afterwards
    assert crm.row(kind, _id(kind)).company_id == crm.row(SyncObjectType.COMPANY, "B").id
    assert crm.stats.conflicts == 0


@KINDS
async def test_no_company_and_not_sent_are_different(crm: Crm, kind: SyncObjectType) -> None:
    await crm.company("A")
    await _put(crm, kind, "A")
    company = crm.row(SyncObjectType.COMPANY, "A").id
    fields = {"first_name": "Ada", "last_name": "Lovelace", "name": "Deal"}
    await crm.send(kind, _id(kind), T0 + timedelta(minutes=1), **fields)  # not sent
    assert crm.row(kind, _id(kind)).company_id == company
    await _put(crm, kind, None, 2)  # the CRM says: no company
    assert crm.row(kind, _id(kind)).company_id is None
    assert PENDING_COMPANY not in crm.mapping(kind, _id(kind)).synced_values
    assert not crm.stats.reasons.keys() & {"association_pending:company"}


@KINDS
async def test_an_older_version_does_not_change_the_link(crm: Crm, kind: SyncObjectType) -> None:
    await crm.company("A")
    await _put(crm, kind, "A", 5)
    assert await _put(crm, kind, "B", 1) == "unchanged"
    assert crm.stats.reasons["stale_update"] == 1 and crm.last.missing_links == []
    assert crm.row(kind, _id(kind)).company_id == crm.row(SyncObjectType.COMPANY, "A").id


async def test_an_older_company_version_does_not_undo_a_newer_one(crm: Crm) -> None:
    await crm.send(SyncObjectType.COMPANY, "A", T0 + timedelta(hours=1), name="New name")
    assert await crm.send(SyncObjectType.COMPANY, "A", T0, name="Old name") == "unchanged"
    assert crm.row(SyncObjectType.COMPANY, "A").name == "New name"


# --- the warning survives failures and retries ------------------------------------------


class SyncRun:
    """The real page loop (``sync._execute``) on the fake database: only the
    token and the provider's pages are faked."""

    def __init__(self, crm: Crm, monkeypatch: pytest.MonkeyPatch) -> None:
        self.crm = crm
        self.pages: list[RecordPage | Exception] = []
        self.job = SyncJob(
            id=uuid.uuid4(),
            organization_id=crm.org,
            integration_connection_id=crm.connection.id,
            object_type="contact",
            sync_type="full",
            started_at=T0,
        )
        crm.connection.status = "connected"
        crm.session.rows += [crm.connection, self.job]

        async def session(*_: Any) -> FakeSession:
            return crm.session

        async def access(*_: Any, **__: Any) -> None:
            return None

        async def fetch(*_: Any) -> tuple[RecordPage, None]:
            page = self.pages.pop(0)
            if isinstance(page, Exception):
                raise page
            return page, None

        monkeypatch.setattr(sync_module, "_tenant_session", session)
        monkeypatch.setattr(sync_module, "_with_access", access)
        monkeypatch.setattr(sync_module, "_fetch", fetch)
        provider = SimpleNamespace(supported_objects=list(SyncObjectType), display_name="Fake")
        self.runtime: Any = SimpleNamespace(
            settings=SimpleNamespace(sync_lease_seconds=30),
            registry=SimpleNamespace(get=lambda _key: provider),
            queue=None,
        )

    async def run(self, *pages: RecordPage | Exception) -> None:
        self.pages = list(pages)
        database: Any = None
        await sync_module._execute(database, self.runtime, self.crm.org, self.job.id, "owner")

    def warnings(self) -> list[IntegrationEvent]:
        return self.crm.session.of(IntegrationEvent)


def _page(*people: tuple[str, str], more: bool = False) -> RecordPage:
    return RecordPage(
        records=[
            ExternalRecord(
                SyncObjectType.CONTACT,
                person,
                T0,
                {"first_name": "A", "last_name": person, "company_external_id": company},
            )
            for person, company in people
        ],
        next_page_token="next" if more else None,
    )


@pytest.fixture
def sync_run(crm: Crm, monkeypatch: pytest.MonkeyPatch) -> SyncRun:
    return SyncRun(crm, monkeypatch)


async def test_the_warning_survives_a_failure_on_a_later_page(sync_run: SyncRun) -> None:
    limited = ProviderError(ProviderErrorCode.RATE_LIMITED, "slow down")
    with pytest.raises(sync_module._JobFailureError):
        await sync_run.run(_page(("p1", "B"), more=True), limited)
    (first,) = sync_run.warnings()  # page 1 is stored, and so is its warning
    assert first.level == "warning" and first.event_type == "sync.company_links_missing"
    assert first.organization_id == sync_run.crm.org
    assert first.integration_connection_id == sync_run.crm.connection.id
    assert first.event_metadata["external_ids"] == ["p1"]
    assert sync_run.crm.session.of(SyncCursor) == []  # the cursor did not move

    # The retry reads page 1 again: only what is new on page 2 is reported.
    await sync_run.run(_page(("p1", "B"), more=True), _page(("p2", "C")))
    assert [e.event_metadata["external_ids"] for e in sync_run.warnings()] == [["p1"], ["p2"]]
    assert len(sync_run.crm.session.of(SyncCursor)) == 1
    await sync_run.run(_page(("p1", "B"), ("p2", "C")))
    assert len(sync_run.warnings()) == 2


async def test_records_and_warning_are_rolled_back_together(sync_run: SyncRun) -> None:
    sync_run.crm.session.commit_error = RuntimeError("connection lost")
    with pytest.raises(RuntimeError):
        await sync_run.run(_page(("p1", "B")))
    assert sync_run.warnings() == [] and sync_run.crm.session.of(Contact) == []
    await sync_run.run(_page(("p1", "B")))
    assert len(sync_run.warnings()) == 1 and len(sync_run.crm.session.of(Contact)) == 1


async def test_a_record_that_was_rolled_back_is_not_reported(crm: Crm) -> None:
    engine = crm.engine()
    original = engine._add_mapping

    def fail(*_: Any) -> None:
        raise IntegrityError("INSERT", {}, Exception("concurrent insert"))

    record = _page(("p1", "B")).records[0]
    engine._add_mapping = fail  # type: ignore[method-assign]
    assert (await engine.ingest(record)).value == "failed" and engine.missing_links == []
    engine._add_mapping = original  # type: ignore[method-assign]
    assert (await engine.ingest(record)).value == "created" and len(engine.missing_links) == 1


async def test_the_advice_fits_the_reason(sync_run: SyncRun) -> None:
    await sync_run.crm.company("gone")
    sync_run.crm.delete_company("gone")
    people = [(f"0035g00000ABCDE{i:03}", "gone" if i % 2 else "new") for i in range(24)]
    await sync_run.run(_page(*people))
    imported, deleted = sync_run.warnings()
    assert imported.event_metadata["reason"] == "not_imported"
    assert "once that company is imported" in imported.message
    assert "duplicate_in_source" in imported.message and "no name" in imported.message
    assert deleted.event_metadata["reason"] == "deleted_in_revnex"
    assert "not imported again" in deleted.message and "Sync companies" not in deleted.message
    for event in (imported, deleted):
        assert (
            event.event_metadata["count"] == 12 and len(event.event_metadata["external_ids"]) == 10
        )
        assert len(event.message) < 500  # nothing was cut off


@KINDS
async def test_a_company_rejected_as_duplicate_restores_nothing(
    crm: Crm, kind: SyncObjectType
) -> None:
    await crm.company("A1", domain="acme.com")
    await _put(crm, kind, "A2")
    assert await crm.company("A2", domain="acme.com") == "failed"
    assert crm.stats.reasons["duplicate_in_source:company"] == 1
    assert not await crm.restore(kind, _id(kind))
    # Corrected in the CRM: imported, and now the link is restored.
    assert await crm.company("A2", domain="acme.org") == "created"
    assert await crm.restore(kind, _id(kind))


# --- tenant isolation --------------------------------------------------------------------


@KINDS
async def test_links_never_cross_organizations_or_connections(
    crm: Crm, kind: SyncObjectType
) -> None:
    other_org = Crm(crm.session)
    other_connection = Crm(crm.session, crm.org)
    await other_org.company("B")
    await other_connection.company("B")
    await _put(crm, kind, "B")
    assert crm.row(kind, _id(kind)).company_id is None
    assert not await crm.restore(kind, _id(kind))
    mapping_id = crm.mapping(kind, _id(kind)).id
    for stranger in (other_org, other_connection):  # cannot touch our record either
        assert not await stranger.engine()._restore_company_link(mapping_id)
    assert crm.row(kind, _id(kind)).company_id is None


async def test_the_search_for_waiting_records_is_scoped(crm: Crm) -> None:
    assert await crm.engine().restore_company_links() is None
    compiled = crm.session.statements[0].compile(dialect=postgresql.dialect())
    sql, params = str(compiled), compiled.params.values()
    assert "organization_id = external_record_mappings_1.organization_id" in sql
    assert "companies.organization_id = external_record_mappings_2.organization_id" in sql
    assert "external_record_mappings_1.organization_id = " in sql
    assert "external_record_mappings_1.integration_connection_id = " in sql
    assert crm.org in params and crm.connection.id in params and PENDING_COMPANY in params


# --- invalid and missing values ----------------------------------------------------------


async def test_an_unusable_value_never_erases_a_valid_one(crm: Crm) -> None:
    await crm.contact()
    await crm.contact(phone="call me maybe")
    contact = crm.row(SyncObjectType.CONTACT, "p1")
    assert contact.phone == PHONE and crm.stats.reasons["dropped_invalid:phone"] == 1
    await crm.contact(phone="+1 415 555 0000")  # still managed: the next valid one applies
    assert contact.phone == "+1 415 555 0000"
    await crm.contact(phone=None)  # sent empty: cleared
    assert contact.phone is None


async def test_company_fields_survive_unusable_and_missing_values(crm: Crm) -> None:
    await crm.company(
        "A", domain="acme.com", website="acme.com", country="US", employee_count=5, industry="X"
    )
    company = crm.row(SyncObjectType.COMPANY, "A")
    assert (
        await crm.company("A", domain="localhost", country="United States", employee_count="many")
        == "unchanged"
    )
    assert (company.domain, company.country, company.employee_count) == ("acme.com", "US", 5)
    assert company.website == "https://acme.com" and company.industry == "X"  # not sent
    assert crm.stats.reasons["dropped_invalid:domain"] == 1
    assert crm.stats.reasons["dropped_invalid:employee_count"] == 1


async def test_country_changes_follow_the_merge_rules(crm: Crm) -> None:
    await crm.company("A", country="US")
    company = crm.row(SyncObjectType.COMPANY, "A")
    await crm.company("A", country=" de ")  # valid: applied
    assert company.country == "DE"
    await crm.company("A", country="Germany")  # unusable: kept AND reported
    assert company.country == "DE" and crm.stats.reasons["dropped_invalid:country"] == 1
    await crm.company("A")  # not sent: kept, nothing to report
    assert company.country == "DE" and not crm.stats.reasons
    await crm.company("A", country="FR")
    assert company.country == "FR"
    await crm.company("A", country=None)  # sent empty: cleared
    assert company.country is None
    await crm.company("A", country="IN")
    company.country = "JP"  # edited in REVNEX: kept
    await crm.company("A", country="US")
    assert company.country == "JP" and crm.stats.conflicts == 1


@pytest.mark.parametrize("domain", ["localhost", "http://intranet/", "acme"])
async def test_an_unusable_domain_no_longer_crashes_the_company_sync(crm: Crm, domain: str) -> None:
    assert await crm.company("A", domain=domain) == "created"
    assert crm.row(SyncObjectType.COMPANY, "A").domain is None


async def test_a_field_is_managed_again_once_both_sides_agree(crm: Crm) -> None:
    await crm.company("A", industry="Old")
    company = crm.row(SyncObjectType.COMPANY, "A")
    company.industry = "Mine"
    await crm.company("A", industry="Theirs")
    assert company.industry == "Mine" and crm.stats.conflicts == 1  # the user's edit is kept
    await crm.company("A", industry="Mine")
    await crm.company("A", industry="New")
    assert company.industry == "New" and crm.stats.conflicts == 0


def test_providers_tell_missing_from_empty() -> None:
    contact = hubspot._normalize(SyncObjectType.CONTACT, {"firstname": "Ada", "phone": ""})
    assert contact == {"first_name": "Ada", "phone": None}
    company = hubspot._normalize(
        SyncObjectType.COMPANY, {"numberofemployees": "12.0", "industry": "REAL_ESTATE"}
    )
    assert company == {"employee_count": 12, "industry": "Real Estate"}
    account = salesforce._normalize(
        SyncObjectType.COMPANY, {"Name": "Acme", "Website": None, "NumberOfEmployees": 7}
    )
    assert account == {"name": "Acme", "website": None, "employee_count": 7}
    assert salesforce._normalize(SyncObjectType.CONTACT, {"AccountId": None}) == {
        "company_external_id": None
    }
    lead = salesforce._normalize(SyncObjectType.LEAD, {"Company": "X", "LeadSource": "Web"})
    assert lead == {"company_name": "X", "source_detail": "Web"}


# --- amount and currency -----------------------------------------------------------------


def _money(crm: Crm) -> tuple[Decimal | None, str | None]:
    deal = crm.row(SyncObjectType.DEAL, "d1")
    return deal.amount, deal.currency


async def test_a_currency_filled_in_by_a_user_does_not_freeze_the_amount(crm: Crm) -> None:
    await crm.deal(amount="100")
    assert _money(crm) == (Decimal("100.00"), None)  # never assumed
    crm.row(SyncObjectType.DEAL, "d1").currency = "USD"
    for amount in ("250", "300"):
        assert await crm.deal(amount=amount) == "updated"
        assert _money(crm) == (Decimal(f"{amount}.00"), "USD") and crm.stats.conflicts == 0
    assert await crm.deal(amount="300") == "unchanged"
    # The CRM starts sending the same currency: fully managed again.
    await crm.deal(amount="300", currency="USD")
    await crm.deal(amount="400", currency="USD")
    assert _money(crm) == (Decimal("400.00"), "USD")


async def test_an_amount_is_never_paired_with_another_currency(crm: Crm) -> None:
    await crm.deal(amount="100", currency="EUR")
    crm.row(SyncObjectType.DEAL, "d1").currency = "USD"  # disagrees with the CRM
    await crm.deal(amount="250", currency="EUR")
    assert _money(crm) == (Decimal("100.00"), "USD") and crm.stats.conflicts == 1
    crm.row(SyncObjectType.DEAL, "d1").amount = Decimal("250.00")
    crm.row(SyncObjectType.DEAL, "d1").currency = "EUR"  # corrected: both agree
    await crm.deal(amount="250", currency="EUR")
    await crm.deal(amount="300", currency="EUR")
    assert _money(crm) == (Decimal("300.00"), "EUR") and crm.stats.conflicts == 0


async def test_an_amount_edited_by_a_user_is_kept(crm: Crm) -> None:
    await crm.deal(amount="100")
    deal = crm.row(SyncObjectType.DEAL, "d1")
    deal.amount, deal.currency = Decimal("80.00"), "USD"
    await crm.deal(amount="250")
    assert _money(crm) == (Decimal("80.00"), "USD") and crm.stats.conflicts == 1


@pytest.mark.parametrize("bad", [{}, {"currency": None}, {"currency": "euro"}])
async def test_a_missing_or_invalid_currency_never_erases_a_valid_one(
    crm: Crm, bad: dict[str, Any]
) -> None:
    await crm.deal(amount="100", currency="EUR")
    await crm.deal(amount="250", stage="Later", **bad)
    assert _money(crm) == (Decimal("100.00"), "EUR")
    assert crm.row(SyncObjectType.DEAL, "d1").stage == "Later"  # the rest still applies
    reason = "currency_invalid" if bad.get("currency") else "currency_missing"
    assert crm.stats.reasons[f"amount_kept:{reason}"] == 1
    await crm.deal(amount="250", currency="EUR")
    assert _money(crm) == (Decimal("250.00"), "EUR")


async def test_an_invalid_currency_is_not_replaced_by_the_users_currency(crm: Crm) -> None:
    await crm.deal(amount="100")
    crm.row(SyncObjectType.DEAL, "d1").currency = "USD"
    await crm.deal(amount="250", currency="EURO")
    assert _money(crm) == (Decimal("100.00"), "USD")  # 250 is not in USD
    assert crm.stats.reasons["amount_kept:currency_invalid"] == 1
    await crm.deal(amount="250", currency="  ")  # sent empty: the user's label applies
    assert _money(crm) == (Decimal("250.00"), "USD")
    await crm.deal(amount=None, currency="EURO")  # no amount: nothing to mislabel
    assert _money(crm) == (None, "USD")


@pytest.mark.parametrize("first", [None, "EUR"], ids=["filled-in", "corrected"])
async def test_the_amount_follows_the_crm_once_it_agrees_with_the_users_currency(
    crm: Crm, first: str | None
) -> None:
    await crm.deal(amount="100", currency=first)
    crm.row(SyncObjectType.DEAL, "d1").currency = "USD"
    for amount in ("250", "300"):  # agrees AND has a new amount at the same time
        assert await crm.deal(amount=amount, currency="USD") == "updated"
        assert _money(crm) == (Decimal(f"{amount}.00"), "USD") and crm.stats.conflicts == 0
    assert await crm.deal(amount="300", currency="USD") == "unchanged"


async def test_a_corrected_currency_code_releases_the_kept_amount(crm: Crm) -> None:
    await crm.deal(amount="100")
    crm.row(SyncObjectType.DEAL, "d1").currency = "USD"
    await crm.deal(amount="250", currency="EURO")
    assert _money(crm) == (Decimal("100.00"), "USD")
    await crm.deal(amount="250", currency="USD")
    assert _money(crm) == (Decimal("250.00"), "USD")


@pytest.mark.parametrize("later", [{}, {"currency": None}, {"currency": "EURO"}])
async def test_a_contradicting_currency_is_remembered(crm: Crm, later: dict[str, Any]) -> None:
    await crm.deal(amount="100")
    crm.row(SyncObjectType.DEAL, "d1").currency = "USD"
    for _ in range(2):
        await crm.deal(amount="250", currency="EUR")
        assert _money(crm) == (Decimal("100.00"), "USD") and crm.stats.conflicts == 1
    await crm.deal(amount="300", **later)  # most likely EUR, certainly not known to be USD
    assert _money(crm) == (Decimal("100.00"), "USD")
    reason = "currency_invalid" if later.get("currency") else "currency_missing"
    assert crm.stats.reasons[f"amount_kept:{reason}"] == 1
    await crm.deal(amount="400", currency="USD")  # the CRM now agrees with the user
    assert _money(crm) == (Decimal("400.00"), "USD")


async def test_accepting_the_crm_currency_follows_the_crm_again(crm: Crm) -> None:
    await crm.deal(amount="100")
    deal = crm.row(SyncObjectType.DEAL, "d1")
    deal.currency = "USD"
    await crm.deal(amount="250", currency="EUR")
    deal.currency = "EUR"
    await crm.deal(amount="250", currency="EUR")
    assert _money(crm) == (Decimal("250.00"), "EUR") and crm.stats.conflicts == 0


async def test_an_amount_edited_by_a_user_is_kept_when_the_currency_agrees(crm: Crm) -> None:
    await crm.deal(amount="100")
    deal = crm.row(SyncObjectType.DEAL, "d1")
    deal.amount, deal.currency = Decimal("80.00"), "USD"
    await crm.deal(amount="250", currency="USD")
    assert _money(crm) == (Decimal("80.00"), "USD") and crm.stats.conflicts == 1


async def test_an_invalid_currency_without_any_known_one_stays_unknown(crm: Crm) -> None:
    await crm.deal(amount="100", currency="EURO")
    await crm.deal(amount="250", currency="EURO")
    assert _money(crm) == (Decimal("250.00"), None)


# --- outcome and close date --------------------------------------------------------------

WON = {"is_won": "true", "is_lost": "false", "is_closed": "true"}
CLOSED_ON = date(2026, 11, 1)


def _closing(crm: Crm) -> tuple[str, date | None, date | None]:
    deal = crm.row(SyncObjectType.DEAL, "d1")
    return deal.status, deal.actual_close_date, deal.expected_close_date


@pytest.mark.parametrize("sent", [{}, {"close_date": "31/03/2027"}], ids=["missing", "invalid"])
async def test_a_closed_deal_keeps_its_close_date(crm: Crm, sent: dict[str, Any]) -> None:
    await crm.deal(**WON, close_date="2026-11-01")
    await crm.deal(**WON, stage="Later", **sent)
    assert _closing(crm) == ("won", CLOSED_ON, None)
    assert crm.row(SyncObjectType.DEAL, "d1").stage == "Later"
    assert crm.stats.reasons["dropped_invalid:close_date"] == len(sent)
    # A corrected outcome still applies, with the known date.
    await crm.deal(is_won="false", is_lost="true", **sent)
    assert _closing(crm) == ("lost", CLOSED_ON, None)
    await crm.deal(**WON, close_date="2026-11-05")  # the next valid date applies
    assert _closing(crm) == ("won", date(2026, 11, 5), None)


@pytest.mark.parametrize("empty", [None, "", "  "])
async def test_an_empty_close_date_is_cleared(crm: Crm, empty: str | None) -> None:
    await crm.deal(**WON, close_date="2026-11-01")
    await crm.deal(**WON, close_date=empty)
    assert _closing(crm) == ("won", None, None)


@pytest.mark.parametrize("sent", [{}, {"close_date": "31/03/2027"}], ids=["missing", "invalid"])
async def test_a_deal_can_close_without_a_usable_date(crm: Crm, sent: dict[str, Any]) -> None:
    await crm.deal(close_date="2026-12-31")
    await crm.deal(**WON, **sent)
    assert _closing(crm) == ("won", None, date(2026, 12, 31))  # never invented
    crm.row(SyncObjectType.DEAL, "d1").actual_close_date = CLOSED_ON  # filled in by a user
    await crm.deal(**WON, **sent)
    assert _closing(crm)[:2] == ("won", CLOSED_ON)


@pytest.mark.parametrize(
    "flags", [{"is_closed": "true"}, {"is_won": "maybe"}, {"is_won": None}, {}]
)
@pytest.mark.parametrize("status", ["won", "lost"])
async def test_an_undecided_outcome_never_reopens_a_closed_deal(
    crm: Crm, status: str, flags: dict[str, Any]
) -> None:
    closed = {"is_won": str(status == "won").lower(), "is_lost": str(status == "lost").lower()}
    await crm.deal(**closed, close_date="2026-11-01")
    later = {"name": "Deal", "close_date": "2027-05-05", **flags}
    await crm.send(SyncObjectType.DEAL, "d1", **later)
    assert _closing(crm) == (status, CLOSED_ON, None)
    assert crm.stats.reasons["outcome_unknown"] == 1
    await crm.deal(close_date="2027-05-05")  # clearly open again: re-opened
    assert _closing(crm) == ("open", None, date(2027, 5, 5))


async def test_a_new_deal_with_an_undecided_outcome_starts_open(crm: Crm) -> None:
    fields = {"name": "Deal", "is_closed": "true", "close_date": "2027-05-05"}
    await crm.send(SyncObjectType.DEAL, "d1", **fields)
    assert _closing(crm) == ("open", None, date(2027, 5, 5))


async def test_an_outcome_edited_by_a_user_is_kept(crm: Crm) -> None:
    await crm.deal()
    deal = crm.row(SyncObjectType.DEAL, "d1")
    deal.status, deal.actual_close_date = "lost", CLOSED_ON
    await crm.deal(**WON, close_date="31/03/2027")
    assert _closing(crm) == ("lost", CLOSED_ON, None) and crm.stats.conflicts == 1


# --- editing a deal without a currency -----------------------------------------------------


@pytest.fixture
def edit_deal(monkeypatch: pytest.MonkeyPatch, detected: list[Any]) -> Any:
    deal = Opportunity(
        id=uuid.uuid4(), name="Deal", status="open", amount=Decimal("100.00"), change_revision=0
    )

    async def get(*_: Any, **__: Any) -> Opportunity:
        return deal

    async def nothing(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(opportunity_service.OpportunityRepository, "get", get)
    monkeypatch.setattr(opportunity_service, "_check_links", nothing)
    monkeypatch.setattr(opportunity_service, "_require_edit", lambda *_: None)
    monkeypatch.setattr(opportunity_service, "record_event", lambda *_, **__: None)
    monkeypatch.setattr(PriorityInvalidation, "apply", nothing)

    class Ctx:
        organization_id = user_id = uuid.uuid4()

    session = FakeSession()

    async def edit(**changes: Any) -> Opportunity:
        return await opportunity_service.update_opportunity(
            session,  # type: ignore[arg-type]
            Ctx(),  # type: ignore[arg-type]
            deal.id,
            OpportunityUpdate(**changes),
        )

    return edit


async def test_unrelated_edits_do_not_need_a_currency(edit_deal: Any) -> None:
    assert (await edit_deal(stage="Negotiation")).stage == "Negotiation"
    # A form that sends every field back unchanged is fine too.
    assert (await edit_deal(name="Renamed", amount="100", currency=None)).name == "Renamed"
    with pytest.raises(AppError, match="currency is required"):
        await edit_deal(amount="200")
    fixed = await edit_deal(amount="200", currency="usd")
    assert (fixed.amount, fixed.currency) == (Decimal("200.00"), "USD")
    with pytest.raises(AppError, match="currency is required"):
        await edit_deal(currency=None)
