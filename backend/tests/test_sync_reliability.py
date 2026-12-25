"""N7-03.1: an incremental sync never silently misses a change.

Everything runs in memory. ``LiveSearch`` models what HubSpot documents about
its search (date filters, one sort, an integer ``after``, a 10,000 result cap,
changes that show up late) on data that is edited WHILE it is read. It is a
model, not the real API.
"""

import json
import random
import uuid
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from types import SimpleNamespace
from typing import Any

import asyncpg
import httpx
import pytest
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.repository import is_data_error
from app.modules.contacts.models import Contact
from app.modules.integrations import ingestion, webhooks
from app.modules.integrations import sync as sync_module
from app.modules.integrations.jobs import SyncRequestResult
from app.modules.integrations.models import (
    IntegrationConnection,
    SyncCursor,
    SyncJob,
    SyncObjectType,
    WebhookEvent,
)
from app.modules.integrations.providers import hubspot
from app.modules.integrations.providers.base import (
    ConnectionAccess,
    ExternalRecord,
    ProviderError,
    ProviderErrorCode,
    RecordPage,
)
from app.modules.integrations.providers.hubspot import HubSpotProvider
from app.modules.integrations.providers.salesforce import SalesforceProvider
from app.modules.integrations.webhooks import parse_hubspot_events, process_webhook_event
from tests.test_crm_merge_rules import Crm, FakeSession, SyncRun
from tests.test_integrations_unit import integration_settings

CONTACT = SyncObjectType.CONTACT
DEAL = SyncObjectType.DEAL
ACCESS = ConnectionAccess("tok", {})


# --- HubSpot paging while records change --------------------------------------------------


class LiveSearch:
    def __init__(self, records: dict[str, datetime]) -> None:
        self.records = {rid: self._ms(when) for rid, when in records.items()}
        self.index = dict(self.records)  # what search filters and sorts by
        self.before_request: Callable[[int], None] = lambda _number: None
        self.searches: list[dict[str, Any]] = []
        self.lists = 0

    @staticmethod
    def _ms(when: datetime) -> int:
        return int(when.timestamp() * 1000)

    def edit(self, rid: str, *, indexed: bool = True) -> None:
        self.records[rid] = self._ms(datetime.now(UTC))
        if indexed:
            self.index[rid] = self.records[rid]

    def _answer(self, ids: list[str], start: int, limit: int) -> httpx.Response:
        body: dict[str, Any] = {
            "total": len(ids),
            "results": [
                {
                    "id": rid,
                    "properties": {
                        "firstname": "A",
                        "lastname": str(self.records[rid]),
                        "lastmodifieddate": str(self.records[rid]),
                    },
                }
                for rid in ids[start : start + limit]
            ],
        }
        if start + limit < len(ids):
            body["paging"] = {"next": {"after": str(start + limit)}}
        return httpx.Response(200, json=body)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.before_request(len(self.searches) + self.lists + 1)
        if request.method == "GET":
            self.lists += 1
            params = request.url.params
            return self._answer(
                sorted(self.records), int(params.get("after", 0)), int(params["limit"])
            )
        body = json.loads(request.content)
        self.searches.append(body)
        start, limit = body.get("after", 0), body["limit"]
        assert isinstance(start, int)
        if start + limit > hubspot.SEARCH_RESULT_CAP:
            return httpx.Response(400, json={"category": "VALIDATION_ERROR"})
        limits = {f["operator"]: int(f["value"]) for f in body["filterGroups"][0]["filters"]}
        found = [
            rid
            for rid, key in self.index.items()
            if limits["GTE"] <= key <= limits.get("LTE", 10**15)
        ]
        return self._answer(sorted(found, key=lambda rid: (self.index[rid], rid)), start, limit)


class HubSpotRun:
    """The real sync loop and the real connector, reading a ``LiveSearch``."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, records: dict[str, datetime]) -> None:
        self.search = LiveSearch(records)
        self.run_state = SyncRun(Crm(), monkeypatch)
        self.session = self.run_state.crm.session
        self.since = datetime.now(UTC) - timedelta(days=30)
        job = self.run_state.job
        self.cursor = SyncCursor(
            organization_id=job.organization_id,
            integration_connection_id=job.integration_connection_id,
            object_type="contact",
            cursor_value=self.since.isoformat(),
        )
        self.session.rows.append(self.cursor)
        client = httpx.AsyncClient(transport=httpx.MockTransport(self.search))
        provider = HubSpotProvider(client, integration_settings())
        self.page_size = 3

        async def fetch(*args: Any) -> tuple[RecordPage, None]:
            since, token = args[-2:]
            page = await provider.fetch_page(
                ACCESS, CONTACT, since=since, page_token=token, page_size=self.page_size
            )
            return page, None

        monkeypatch.setattr(sync_module, "_fetch", fetch)

    async def sync(self) -> Any:
        run = self.run_state
        run.job.sync_type = "incremental"
        run.job.started_at = datetime.now(UTC)
        database: Any = None
        return await sync_module._execute(database, run.runtime, run.crm.org, run.job.id, "owner")

    def imported(self) -> dict[str, int]:
        mappings = self.session.of(sync_module.ExternalRecordMapping)
        return {m.external_record_id: LiveSearch._ms(m.external_updated_at) for m in mappings}


def _ago(hours: float) -> datetime:
    return datetime.now(UTC) - timedelta(hours=hours)


async def test_an_edit_between_pages_hides_no_other_record(monkeypatch: pytest.MonkeyPatch) -> None:
    run = HubSpotRun(monkeypatch, {f"r{i}": _ago(20 - i) for i in range(9)})

    def edit(number: int) -> None:
        if number == 2:
            run.search.edit("r0")  # moves to the end: everything else moves up

    run.search.before_request = edit
    stats = await run.sync()
    assert run.imported() == run.search.records  # also the new version of r0
    assert stats.created == 9 and stats.updated == 1
    assert run.search.lists == 0  # no full read was needed


async def test_a_quiet_sync_counts_every_record_once(monkeypatch: pytest.MonkeyPatch) -> None:
    run = HubSpotRun(monkeypatch, {f"r{i}": _ago(20 - i) for i in range(9)})
    stats = await run.sync()
    assert (stats.fetched, stats.created, stats.unchanged) == (9, 9, 0)


async def test_many_records_with_one_time_are_all_read(monkeypatch: pytest.MonkeyPatch) -> None:
    same = _ago(5)
    records = {f"s{i:02}": same for i in range(11)} | {"later": _ago(1), "first": _ago(9)}
    run = HubSpotRun(monkeypatch, records)
    await run.sync()
    assert run.imported() == run.search.records and run.search.lists == 0


async def test_an_edit_inside_a_group_with_one_time_hides_nothing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    same = _ago(5)
    run = HubSpotRun(monkeypatch, {f"s{i:02}": same for i in range(11)})

    def edit(number: int) -> None:
        if number in (3, 6):
            run.search.edit(f"s{number - 3:02}")

    run.search.before_request = edit
    await run.sync()
    assert run.imported() == run.search.records


async def test_a_group_beyond_the_result_cap_needs_a_full_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(hubspot, "SEARCH_RESULT_CAP", 9)
    same = _ago(5)
    run = HubSpotRun(monkeypatch, {f"s{i:02}": same for i in range(15)})
    run.search.records["later"] = run.search.index["later"] = LiveSearch._ms(_ago(1))
    await run.sync()
    assert run.search.lists > 0 and run.imported() == run.search.records
    # The cursor passed the group: the next sync does not read everything again.
    run.search.lists = 0
    await run.sync()
    assert run.search.lists == 0


async def test_a_group_that_keeps_changing_needs_a_full_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    same = _ago(5)
    run = HubSpotRun(monkeypatch, {f"s{i:02}": same for i in range(40)})
    run.search.before_request = lambda number: run.search.edit(f"s{39 - number:02}")
    monkeypatch.setattr(hubspot, "MAX_TIE_RESTARTS", 2)
    await run.sync()
    assert run.search.lists > 0
    assert run.imported().keys() == run.search.records.keys()


async def test_without_a_total_a_group_is_not_trusted(monkeypatch: pytest.MonkeyPatch) -> None:
    same = _ago(5)
    run = HubSpotRun(monkeypatch, {f"s{i:02}": same for i in range(7)})
    answer = run.search._answer

    def without_total(*args: Any) -> httpx.Response:
        body = answer(*args).json()
        del body["total"]
        return httpx.Response(200, json=body)

    monkeypatch.setattr(run.search, "_answer", without_total)
    await run.sync()
    assert run.search.lists > 0 and run.imported() == run.search.records


async def test_a_late_search_index_does_not_make_the_sync_jump_ahead(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = HubSpotRun(monkeypatch, {f"r{i}": _ago(20 - i) for i in range(9)})
    # Edited, but search still sorts it by its old time: it shows "now" on page 1.
    run.search.edit("r2", indexed=False)
    await run.sync()
    assert run.imported() == run.search.records


async def test_a_page_of_unsettled_records_is_retried_later(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = HubSpotRun(monkeypatch, {f"r{i}": _ago(20 - i) for i in range(9)})
    for i in range(3):
        run.search.edit(f"r{i}", indexed=False)
    with pytest.raises(sync_module._JobFailureError) as failure:
        await run.sync()
    assert failure.value.retryable and failure.value.retry_after
    assert run.cursor.cursor_value == run.since.isoformat()  # not moved
    run.search.index = dict(run.search.records)
    await run.sync()
    assert run.imported() == run.search.records


@pytest.mark.parametrize("seed", range(12))
async def test_random_edits_never_hide_a_settled_record(
    monkeypatch: pytest.MonkeyPatch, seed: int
) -> None:
    rng = random.Random(seed)  # noqa: S311 - reproducible test data
    times = [_ago(rng.uniform(0.2, 48)) for _ in range(4)]
    records = {f"r{i:02}": rng.choice(times) for i in range(14)}
    records |= {f"n{i}": _ago(rng.uniform(0, 0.05)) for i in range(3)}  # recent changes
    run = HubSpotRun(monkeypatch, records)
    run.page_size = rng.choice([2, 3, 5])
    if seed % 3 == 0:
        monkeypatch.setattr(hubspot, "SEARCH_RESULT_CAP", 4 * run.page_size)

    def edit(_number: int) -> None:
        if rng.random() < 0.4:
            run.search.edit(rng.choice(list(records)))

    run.search.before_request = edit
    await run.sync()
    # Whatever was not read in its newest version is after the cursor...
    cursor = LiveSearch._ms(datetime.fromisoformat(run.cursor.cursor_value or ""))
    imported = run.imported()
    missed = [rid for rid, when in run.search.records.items() if imported.get(rid) != when]
    assert all(run.search.records[rid] >= cursor for rid in missed)
    # ...so the next sync has it.
    run.search.before_request = lambda _number: None
    monkeypatch.setattr(hubspot, "SEARCH_RESULT_CAP", 10_000)
    await run.sync()
    assert run.imported() == run.search.records


@pytest.mark.parametrize("token", ["9950", "not-a-token", "[1]", '["a",null,1,0,null,0]', "{}"])
async def test_a_foreign_paging_token_is_refused(token: str) -> None:
    def unexpected(_request: httpx.Request) -> httpx.Response:
        raise AssertionError("nothing may be sent")

    client = httpx.AsyncClient(transport=httpx.MockTransport(unexpected))
    provider = HubSpotProvider(client, integration_settings())
    with pytest.raises(ProviderError) as refused:
        await provider.fetch_page(ACCESS, CONTACT, since=_ago(1), page_token=token, page_size=10)
    assert refused.value.code is ProviderErrorCode.INVALID_RESPONSE


# --- one bad record -----------------------------------------------------------------------


@pytest.fixture
def crm(monkeypatch: pytest.MonkeyPatch) -> Crm:
    """Signals and stored priorities need a database; they are not the subject here."""

    async def nothing(*_: Any, **__: Any) -> list[Any]:
        return []

    monkeypatch.setattr(ingestion, "detect_opportunity_signals", nothing)
    monkeypatch.setattr(ingestion.PriorityInvalidation, "watch_currencies", nothing)
    return Crm()


def _database_error(sqlstate: str | None, cause: Exception | None = None) -> DBAPIError:
    class RefusedError(Exception):
        pass

    orig = RefusedError("secret value")
    orig.sqlstate = sqlstate  # type: ignore[attr-defined]
    orig.__cause__ = cause
    return DBAPIError("INSERT", {}, orig)


def _contact(external_id: str = "p1", **fields: Any) -> ExternalRecord:
    return ExternalRecord(
        CONTACT, external_id, _ago(1), {"first_name": "Ada", "last_name": "L"} | fields
    )


async def test_characters_postgresql_cannot_store_are_removed_and_reported() -> None:
    crm = Crm()
    record = _contact(last_name="Love\x00lace\ud83d", job_title="CTO 🚀")
    assert (await crm.engine().ingest(record)).value == "created"
    person = crm.row(CONTACT, "p1")
    assert person.last_name == "Lovelace" and person.job_title == "CTO 🚀"
    assert crm.stats.reasons["removed_characters:last_name"] == 1
    assert "removed_characters:job_title" not in crm.stats.reasons


async def test_a_required_value_that_is_empty_without_them_is_missing() -> None:
    crm = Crm()
    assert (await crm.engine().ingest(_contact(last_name="\x00"))).value == "skipped"
    assert crm.stats.reasons["missing:last_name"] == 1


async def test_a_record_id_is_never_repaired() -> None:
    crm = Crm()
    assert (await crm.engine().ingest(_contact("p\x001"))).value == "failed"
    assert "\x00" not in (crm.stats.summary() or "")
    assert crm.stats.reasons["invalid:external_id"] == 1


async def _send(crm: Crm, kind: SyncObjectType, external_id: str, hours: float, **f: Any) -> str:
    record = ExternalRecord(kind, external_id, _ago(hours), f)
    return (await crm.engine().ingest(record)).value


async def test_an_unusable_amount_never_becomes_another_amount(crm: Crm) -> None:
    await _send(crm, DEAL, "d1", 2, name="Deal", amount="500", currency="USD")
    await _send(crm, DEAL, "d1", 1, name="Deal", amount="1\x000", currency="USD")
    assert crm.row(DEAL, "d1").amount == Decimal("500.00")
    assert crm.stats.reasons["dropped_invalid:amount"] == 1


async def test_an_unusable_currency_never_becomes_another_currency(crm: Crm) -> None:
    await _send(crm, DEAL, "d1", 2, name="Deal", amount="500", currency="EUR")
    await _send(crm, DEAL, "d1", 1, name="Deal", amount="500", currency="US\x00D")
    deal = crm.row(DEAL, "d1")
    assert (deal.amount, deal.currency) == (Decimal("500.00"), "EUR")
    assert crm.stats.reasons["dropped_invalid:currency"] == 1


@pytest.mark.parametrize("email", ["b\x00ob@x.com", "b\ud83dob@x.com", "bob@x.com\x00"])
async def test_an_unusable_email_never_finds_another_person(crm: Crm, email: str) -> None:
    bob = Contact(
        id=uuid.uuid4(),
        organization_id=crm.org,
        first_name="Bob",
        last_name="B",
        email="bob@x.com",
    )
    crm.session.rows.append(bob)
    names = {"first_name": "Eve", "last_name": "E"}
    assert (
        await _send(crm, CONTACT, "p1", 1, **names, email=email, phone="+1 415 555 2671")
        == "failed"
    )
    assert bob.phone is None and crm.session.of(sync_module.ExternalRecordMapping) == []
    assert crm.stats.reasons["invalid:email"] == 1


@pytest.mark.parametrize("unusable", ["1\x002", "12\x00", "\ud83d12"])
@pytest.mark.parametrize("kind", [CONTACT, DEAL])
async def test_an_unusable_company_id_never_names_a_company(
    crm: Crm, kind: SyncObjectType, unusable: str
) -> None:
    for company in ("12", "7"):
        await _send(crm, SyncObjectType.COMPANY, company, 3, name=f"Company {company}")
    seven = crm.row(SyncObjectType.COMPANY, "7").id
    names = {"first_name": "A", "last_name": "B", "name": "Deal"}
    await _send(crm, kind, "new", 2, **names, company_external_id=unusable)
    assert crm.row(kind, "new").company_id is None
    # A valid link is kept, and the rest of the record is still applied.
    await _send(crm, kind, "old", 2, **names, company_external_id="7")
    changed = names | {"last_name": "Changed", "name": "Changed"}
    outcome = await _send(crm, kind, "old", 1, **changed, company_external_id=unusable)
    assert outcome == "updated" and crm.row(kind, "old").company_id == seven
    assert crm.stats.samples["dropped_invalid:company_external_id"] == ["old"]


async def test_an_unusable_contact_id_never_names_a_contact(crm: Crm) -> None:
    for person in ("12", "7"):
        await _send(crm, CONTACT, person, 3, first_name="A", last_name=person)
    await _send(crm, DEAL, "d1", 2, name="Deal", contact_external_id="7")
    await _send(crm, DEAL, "d1", 1, name="Deal", contact_external_id="1\x002")
    assert crm.row(DEAL, "d1").contact_id == crm.row(CONTACT, "7").id


async def test_only_free_text_is_cleaned(crm: Crm) -> None:
    fields = dict.fromkeys(
        [
            *("name", "first_name", "last_name", "company_name", "job_title"),
            *("description", "industry", "stage"),
            *("amount", "currency", "email", "domain", "website", "phone", "country"),
            *("pipeline", "probability", "close_date", "employee_count", "is_won"),
            *("company_external_id", "contact_external_id"),
        ],
        "1\x002",
    )
    cleaned = crm.engine()._storable(ExternalRecord(CONTACT, "p1", None, fields)).fields
    assert {name for name, value in cleaned.items() if value == "12"} == {
        *("name", "first_name", "last_name", "company_name", "job_title"),
        *("description", "industry", "stage"),
    }
    assert {value for value in cleaned.values()} == {"12", "1\x002"}


async def test_text_without_a_usable_character_does_not_clear_a_value(crm: Crm) -> None:
    names = {"first_name": "Ada", "last_name": "L"}
    await _send(crm, CONTACT, "p1", 2, **names, job_title="CTO")
    await _send(crm, CONTACT, "p1", 1, **names, job_title=" \x00 ")
    assert crm.row(CONTACT, "p1").job_title == "CTO"


async def test_a_value_the_database_refuses_fails_only_its_record() -> None:
    crm = Crm()
    engine = crm.engine()
    add_mapping = engine._add_mapping

    def refuse(record: ExternalRecord, *args: Any) -> None:
        if record.external_id == "bad":
            raise _database_error("22001")
        add_mapping(record, *args)

    engine._add_mapping = refuse  # type: ignore[method-assign]
    assert (await engine.ingest(_contact("bad"))).value == "failed"
    assert (await engine.ingest(_contact("good"))).value == "created"
    assert len(crm.session.of(type(crm.row(CONTACT, "good")))) == 1  # "bad" was rolled back
    assert crm.stats.samples["invalid:refused_by_database"] == ["bad"]
    assert "secret value" not in (crm.stats.summary() or "")
    # The same value would fail again: the cursor is not held.
    assert crm.stats.retry_from is None and not crm.stats.retry_without_timestamp


@pytest.mark.parametrize(
    "sqlstate",
    ["40P01", "40001", "55P03", "57014", "57P01", "53300", "08006", "42703", "42501", None],
)
async def test_real_database_failures_still_stop_the_job(sqlstate: str | None) -> None:
    engine = Crm().engine()

    def fail(*_: Any) -> None:
        raise _database_error(sqlstate)

    engine._add_mapping = fail  # type: ignore[method-assign]
    with pytest.raises(DBAPIError):
        await engine.ingest(_contact())


async def test_a_conflict_is_still_retried() -> None:
    crm = Crm()
    engine = crm.engine()

    def conflict(*_: Any) -> None:
        raise IntegrityError("INSERT", {}, Exception("concurrent insert"))

    engine._add_mapping = conflict  # type: ignore[method-assign]
    record = _contact()
    assert (await engine.ingest(record)).value == "failed"
    assert crm.stats.retry_from == record.updated_at


def test_which_errors_are_about_the_data() -> None:
    client_side = next(
        cls for cls in asyncpg.InterfaceError.__subclasses__() if issubclass(cls, ValueError)
    )
    assert is_data_error(_database_error(None, client_side("invalid input for query argument")))
    assert is_data_error(_database_error("22021"))
    assert not is_data_error(_database_error(None, asyncpg.InterfaceError("connection is closed")))
    lost = _database_error("22021")
    lost.connection_invalidated = True
    assert not is_data_error(lost)


# --- incomplete Salesforce answers ----------------------------------------------------------

_ROW = {"Id": "003000000000001AAA", "SystemModstamp": "2026-12-01T09:00:00.000+0000"}


async def _salesforce_page(content: bytes) -> RecordPage:
    transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=content))
    provider = SalesforceProvider(httpx.AsyncClient(transport=transport), integration_settings())
    access = ConnectionAccess("tok", {"instance_url": "https://acme.my.salesforce.com"})
    return await provider.fetch_page(access, CONTACT, since=None, page_token=None, page_size=100)


@pytest.mark.parametrize(
    "content",
    [
        json.dumps({"done": False, "records": [_ROW]}).encode(),
        json.dumps({"done": False, "records": [_ROW], "nextRecordsUrl": ""}).encode(),
        json.dumps({"records": [_ROW]}).encode(),  # does not say whether it is the end
        json.dumps({"done": True}).encode(),
        json.dumps({"done": True, "records": [_ROW]}).encode()[:-9],  # cut off
    ],
)
async def test_an_incomplete_salesforce_answer_is_retried(content: bytes) -> None:
    with pytest.raises(ProviderError) as incomplete:
        await _salesforce_page(content)
    assert incomplete.value.code is ProviderErrorCode.INCOMPLETE_RESPONSE
    assert incomplete.value.retryable


async def test_complete_salesforce_answers_are_read() -> None:
    last = await _salesforce_page(json.dumps({"done": True, "records": [_ROW]}).encode())
    assert len(last.records) == 1 and last.next_page_token is None
    url = "/services/data/v66.0/query/01g-100"
    more = {"done": False, "records": [_ROW], "nextRecordsUrl": url}
    assert (await _salesforce_page(json.dumps(more).encode())).next_page_token == url


async def test_an_incomplete_answer_does_not_move_the_cursor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run = SyncRun(Crm(), monkeypatch)
    incomplete = ProviderError(ProviderErrorCode.INCOMPLETE_RESPONSE, "cut off")
    with pytest.raises(sync_module._JobFailureError) as failure:
        await run.run(RecordPage([_contact()], "next"), incomplete)
    assert failure.value.retryable
    assert run.crm.session.of(SyncCursor) == []


# --- webhooks: which notifications are the same ---------------------------------------------

_EVENT = {
    "eventId": 1,
    "subscriptionId": 5,
    "portalId": 7,
    "occurredAt": 1000,
    "subscriptionType": "contact.propertyChange",
    "attemptNumber": 0,
    "objectId": 9,
    "propertyName": "email",
}


def _key(**changes: Any) -> str:
    (event,) = parse_hubspot_events(json.dumps([_EVENT | changes]).encode())
    return event.event_id


def test_a_repeated_delivery_is_the_same_notification() -> None:
    assert _key(attemptNumber=3) == _key()
    assert len(_key(eventId="9" * 400)) <= 255


@pytest.mark.parametrize(
    "change",
    [
        {"objectId": 10},
        {"occurredAt": 1001},
        {"subscriptionType": "contact.deletion"},
        {"propertyName": "phone"},
        {"eventId": 2},
    ],
)
def test_different_changes_with_one_event_id_are_kept_apart(change: dict[str, Any]) -> None:
    assert _key(**change) != _key()


# --- webhooks: a change during a running sync -----------------------------------------------


class EventStore(FakeSession):
    """Evaluates the webhook queries' real WHERE clauses on in-memory rows."""

    def __init__(self) -> None:
        super().__init__()
        self.locked: set[uuid.UUID] = set()  # rows another worker holds
        self.info: dict[str, Any] = {}

    async def scalar(self, statement: Any) -> Any:
        def value(row: Any, side: Any) -> Any:
            if hasattr(side, "clauses"):
                return tuple(value(row, part) for part in side.clauses)
            if hasattr(side, "table"):
                return getattr(row, side.key)
            return [*side.value] if isinstance(side.value, list) else side.value

        described = statement.column_descriptions[0]
        for row in self.of(described["entity"]):
            if statement._for_update_arg is not None and row.id in self.locked:
                continue
            if all(
                clause.operator(value(row, clause.left), value(row, clause.right))
                for clause in statement.whereclause.clauses
            ):
                return row if described["expr"] is described["entity"] else row.id
        return None

    async def rollback(self) -> None:
        self._rollback()


class Hooks:
    def __init__(self, monkeypatch: pytest.MonkeyPatch) -> None:
        self.store = EventStore()
        self.org = uuid.uuid4()
        self.connection = self.add_connection(self.org)
        self.number = 0

        async def create(
            _session: Any, connection: Any, types: list[SyncObjectType], **_: Any
        ) -> SyncRequestResult:
            """Like the real one: at most one active job per connection and type."""
            key = (connection.id, types[0].value)
            if any(
                (j.integration_connection_id, j.object_type) == key
                and j.status in ("pending", "running")
                for j in self.store.of(SyncJob)
            ):
                return SyncRequestResult([], types)
            return SyncRequestResult([self.job("pending", types[0].value, connection)], [])

        async def nothing(*_: Any, **__: Any) -> None:
            return None

        monkeypatch.setattr(webhooks, "create_sync_jobs", create)
        monkeypatch.setattr(webhooks, "publish_jobs", nothing)
        monkeypatch.setattr(webhooks, "set_current_organization", nothing)
        provider = SimpleNamespace(supported_objects=list(SyncObjectType))
        self.runtime: Any = SimpleNamespace(
            registry=SimpleNamespace(get=lambda _key: provider),
            settings=SimpleNamespace(sync_max_attempts=5),
            queue=None,
        )

    def add_connection(self, org: uuid.UUID) -> IntegrationConnection:
        connection = IntegrationConnection(
            id=uuid.uuid4(), organization_id=org, provider="hubspot", status="connected"
        )
        self.store.rows.append(connection)
        return connection

    def job(self, status: str, kind: str = "contact", connection: Any = None) -> SyncJob:
        connection = connection or self.connection
        job = SyncJob(
            id=uuid.uuid4(),
            organization_id=connection.organization_id,
            integration_connection_id=connection.id,
            object_type=kind,
            status=status,
        )
        self.store.rows.append(job)
        return job

    def event(self, kind: str = "contact", connection: Any = None) -> WebhookEvent:
        connection = connection or self.connection
        self.number += 1
        event = WebhookEvent(
            id=uuid.uuid4(),
            organization_id=connection.organization_id,
            integration_connection_id=connection.id,
            object_type=kind,
            processing_status="received",
            received_at=_ago(1) + timedelta(seconds=self.number),
        )
        self.store.rows.append(event)
        return event

    async def process(self, event: WebhookEvent) -> str:
        database: Any = SimpleNamespace(session_factory=lambda: self.store)
        return await process_webhook_event(database, self.runtime, event.organization_id, event.id)


@pytest.fixture
def hooks(monkeypatch: pytest.MonkeyPatch) -> Hooks:
    return Hooks(monkeypatch)


async def test_a_change_during_a_running_sync_waits_for_the_next_one(hooks: Hooks) -> None:
    running = hooks.job("running")
    event = hooks.event()
    for _ in range(2):  # the sweeper may hand it out many times
        assert await hooks.process(event) == "deferred"
        assert event.processing_status == "received" and event.processed_at is None
    running.status = "completed"
    assert await hooks.process(event) == "processed"
    assert event.processing_status == "processed"
    assert [j.status for j in hooks.store.of(SyncJob)] == ["completed", "pending"]


async def test_a_sync_that_has_not_started_covers_the_change(hooks: Hooks) -> None:
    hooks.job("pending")
    event = hooks.event()
    assert await hooks.process(event) == "coalesced"
    assert event.processing_status == "processed"


async def test_a_burst_leaves_one_waiting_event(hooks: Hooks) -> None:
    hooks.job("running")
    first, *rest = [hooks.event() for _ in range(5)]
    assert await hooks.process(first) == "deferred"
    assert {await hooks.process(event) for event in rest} == {"coalesced"}
    # Also when the later ones come first: the earliest one always waits.
    assert first.processing_status == "received"


async def test_an_event_in_progress_elsewhere_covers_nothing(hooks: Hooks) -> None:
    hooks.job("running")
    first, second = hooks.event(), hooks.event()
    hooks.store.locked.add(first.id)
    assert await hooks.process(second) == "deferred"


async def test_waiting_events_cover_only_their_own_kind_and_connection(hooks: Hooks) -> None:
    other = hooks.add_connection(hooks.org)
    foreign = hooks.add_connection(uuid.uuid4())
    hooks.event(kind="deal")
    hooks.event(connection=other)
    hooks.event(connection=foreign)
    hooks.job("pending", "deal")
    hooks.job("pending", connection=other)
    hooks.job("pending", connection=foreign)
    hooks.job("running")
    assert await hooks.process(hooks.event()) == "deferred"


async def test_a_waiting_event_ends_with_a_disconnect(hooks: Hooks) -> None:
    hooks.job("running")
    event = hooks.event()
    assert await hooks.process(event) == "deferred"
    hooks.connection.status = "disconnected"
    assert await hooks.process(event) == "ignored"
    assert event.processing_status == "ignored"
