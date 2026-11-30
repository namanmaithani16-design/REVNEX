"""Priority worker loop (Sprint 4E-3b.2c, Phase 2b-2c), no database.

Settings, the deadlock-safety check (parsing and the strict rule), chunking per
organization, the rotating-cursor walk over an in-memory discovery, cycle
skipping, loop survival, and the worker's startup decisions.
"""

import asyncio
import uuid
from datetime import UTC, datetime
from typing import Any

import pytest
from pydantic import ValidationError

import app.worker as worker_module
from app.modules.intelligence import loop as loop_module
from app.modules.intelligence.loop import (
    DeadlockSafety,
    Key,
    PriorityLoop,
    PrioritySafetyError,
    check_lock_timeout,
    organization_chunks,
    parse_duration_ms,
)
from tests.conftest import UNUSED_REDIS_URL, make_settings

API = "postgresql+asyncpg://revnex_app:a-long-enough-password-123@db.example:5432/revnex"
WORKER = "postgresql+asyncpg://revnex_worker:another-long-password-456@db.example:5432/revnex"
NOW = datetime(2026, 12, 1, 12, 0, tzinfo=UTC)


# --- settings -----------------------------------------------------------------------------------


def test_the_priority_worker_is_off_by_default() -> None:
    settings = make_settings()
    assert settings.priority_worker_enabled is False
    assert settings.priority_lock_timeout_ms == 500
    assert settings.priority_batch_size == 25
    assert settings.priority_discovery_page_size == 200


@pytest.mark.parametrize(
    "overrides",
    [
        {"priority_poll_seconds": 0},
        {"priority_batch_size": 0},
        {"priority_batch_size": 201},
        {"priority_discovery_page_size": 1001},
        {"priority_lock_timeout_ms": 0},
        {"priority_lock_timeout_ms": 60_001},
        {"priority_statement_timeout_seconds": 0},
    ],
)
def test_priority_settings_are_validated(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        make_settings(**overrides)


# --- deadlock safety ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "ms"),
    [
        ("1000ms", 1000),
        ("1s", 1000),
        ("1.5s", 1500),
        ("2min", 120_000),
        ("750", 750),
        ("500us", 0.5),
    ],
)
def test_postgresql_durations_are_parsed(value: str, ms: float) -> None:
    assert parse_duration_ms(value) == ms


@pytest.mark.parametrize("value", ["", "fast", "1 week", "-1s", "1e3ms"])
def test_unreadable_durations_fail_closed(value: str) -> None:
    with pytest.raises(PrioritySafetyError):
        parse_duration_ms(value)


def test_the_lock_timeout_must_be_strictly_below_every_deadlock_timeout() -> None:
    assert check_lock_timeout(500, [("session", "1000ms")]) == DeadlockSafety(
        500, 1000.0, ("session",)
    )
    with pytest.raises(PrioritySafetyError, match="strictly below"):
        check_lock_timeout(1000, [("session", "1s")])  # equal is NOT enough
    with pytest.raises(PrioritySafetyError, match="strictly below"):
        check_lock_timeout(2000, [("session", "1s")])
    # An override for the API's role is smaller: it decides.
    with pytest.raises(PrioritySafetyError, match=r"\(400 ms\)"):
        check_lock_timeout(500, [("session", "1s"), ("this database, role revnex_app", "400ms")])
    safety = check_lock_timeout(300, [("session", "1s"), ("all databases", "400ms")])
    assert safety.deadlock_timeout_ms == 400 and safety.sources == ("all databases", "session")


def test_missing_or_unreadable_settings_fail_closed() -> None:
    with pytest.raises(PrioritySafetyError, match="could not be read"):
        check_lock_timeout(500, [])
    with pytest.raises(PrioritySafetyError, match="could not be read"):
        check_lock_timeout(500, [("all databases", "2s")])  # no session value
    with pytest.raises(PrioritySafetyError, match="unreadable"):
        check_lock_timeout(500, [("session", "1s"), ("role revnex_app", "soon")])
    with pytest.raises(PrioritySafetyError, match="not positive"):
        check_lock_timeout(1, [("session", "0")])


# --- chunking and the rotating walk ---------------------------------------------------------------


def _keys(orgs: int, per_org: int) -> list[Key]:
    keys = [(uuid.uuid4(), uuid.uuid4()) for _ in range(orgs) for _ in range(per_org)]
    pairs = [(org, uuid.uuid4()) for org, _ in keys]
    return sorted(pairs, key=lambda k: (str(k[0]), str(k[1])))


def test_chunks_never_mix_organizations_and_keep_the_order() -> None:
    a, b = sorted((uuid.uuid4(), uuid.uuid4()), key=str)
    ids = sorted((uuid.uuid4() for _ in range(5)), key=str)
    keys = [(a, ids[0]), (a, ids[1]), (a, ids[2]), (b, ids[3]), (b, ids[4])]
    chunks = organization_chunks(keys, 2)
    assert chunks == [(a, keys[0:2]), (a, keys[2:3]), (b, keys[3:5])]
    assert organization_chunks([], 3) == []


class _MemoryLoop(PriorityLoop):
    """Discovery from an in-memory set of due keys (the database is not used)."""

    def __init__(self, due: list[Key], *, page_size: int, batch_size: int) -> None:
        super().__init__(
            None,  # type: ignore[arg-type]
            make_settings(priority_discovery_page_size=page_size, priority_batch_size=batch_size),
        )
        self.due = sorted(due, key=lambda k: (str(k[0]), str(k[1])))
        self.calls = 0

    async def discover(self, kind: str, *, now: datetime, after: Key | None) -> list[Key]:
        self.calls += 1
        if after is None:
            later = self.due
        else:
            later = [k for k in self.due if (str(k[0]), str(k[1])) > (str(after[0]), str(after[1]))]
        return later[: self.page_size]


async def _walk(
    loop: _MemoryLoop, *, batches: int | None = None, done: set[Key] | None = None
) -> list[Key]:
    handled: list[Key] = []
    count = 0

    async def handler(org: uuid.UUID, keys: list[Key]) -> None:
        nonlocal count
        count += 1
        assert all(k[0] == org for k in keys)  # one organization per batch
        handled.extend(keys)
        for key in keys:
            if done is not None and key in done:
                loop.due.remove(key)  # processed: no longer due

    await loop._walk(
        "company_due",
        handler,
        loop.batch_size,
        now=NOW,
        rotate=True,
        stopping=lambda: batches is not None and count >= batches,
    )
    return handled


async def test_a_full_pass_visits_every_key_once_and_resets_the_cursor() -> None:
    keys = _keys(3, 3)
    loop = _MemoryLoop(keys, page_size=4, batch_size=2)
    assert await _walk(loop) == keys
    assert loop.cursors["company_due"] is None  # next cycle starts at the beginning


async def test_the_cursor_resumes_and_wraps_around_once() -> None:
    """Keys that stay due (e.g. busy) are not revisited before every other
    key had its turn: the second cycle continues after the first one's last
    key, wraps, and stops at its own start."""
    keys = _keys(2, 3)
    loop = _MemoryLoop(keys, page_size=2, batch_size=1)
    assert await _walk(loop, batches=2) == keys[:2]
    assert loop.cursors["company_due"] == keys[1]
    assert await _walk(loop, batches=3) == keys[2:5]
    # Unlimited: one full pass from the cursor, wrapping up to its start ...
    assert await _walk(loop) == [keys[5], *keys[:5]]
    assert loop.cursors["company_due"] is None  # ... and that completes a pass


async def test_a_permanently_busy_first_key_does_not_starve_the_others() -> None:
    keys = _keys(3, 2)
    loop = _MemoryLoop(keys, page_size=3, batch_size=1)
    processed = set(keys[1:])  # keys[0] stays due forever (always busy)
    seen: list[Key] = []
    for _ in range(len(keys)):  # one batch per cycle
        seen += await _walk(loop, batches=1, done=processed)
    assert set(seen) == set(keys)  # every key had its turn
    assert loop.due == [keys[0]]


# --- the cycle and the loop -------------------------------------------------------------------


async def test_a_cycle_is_skipped_when_safety_cannot_be_verified(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = _MemoryLoop(_keys(1, 2), page_size=10, batch_size=5)

    async def unsafe() -> DeadlockSafety:
        raise PrioritySafetyError("deadlock_timeout could not be verified (OperationalError)")

    monkeypatch.setattr(loop, "verify", unsafe)
    report = await loop.run_cycle()
    assert report.skipped == "deadlock_safety" and report.counts == {}
    assert loop.calls == 0  # no discovery, no processing


async def test_the_loop_survives_a_failed_cycle_and_stops_on_request(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loop = _MemoryLoop([], page_size=10, batch_size=5)
    loop.poll_seconds = 0.01
    stop = asyncio.Event()
    cycles = 0

    async def cycle(*_: Any, **__: Any) -> Any:
        nonlocal cycles
        cycles += 1
        if cycles == 1:
            raise RuntimeError("secret customer data")  # logged by type only
        stop.set()
        return loop_module.CycleReport()

    monkeypatch.setattr(loop, "run_cycle", cycle)
    await asyncio.wait_for(loop.run(stop), timeout=5)
    assert cycles == 2


# --- worker startup ---------------------------------------------------------------------------


class _Database:
    def __init__(self) -> None:
        self.disposed = False

    def from_settings(self, *_: Any, **__: Any) -> "_Database":
        return self

    async def dispose(self) -> None:
        self.disposed = True


class _Redis:
    def __init__(self, client: Any) -> None:
        self.client = client
        self.closed = False

    async def close(self) -> None:
        self.closed = True


class _Http:
    async def aclose(self) -> None:
        return None


@pytest.fixture
def startup(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    state: dict[str, Any] = {"database": _Database(), "redis": [], "workers": [], "verified": 0}

    def redis(client: Any) -> _Redis:
        made = _Redis(client)
        state["redis"].append(made)
        return made

    async def identity_ok(_database: Any) -> None:
        return None

    class _Worker:
        def __init__(self, *_: Any, priority: Any = None, **__: Any) -> None:
            state["workers"].append(priority)

        async def run(self, *_: Any, **__: Any) -> None:
            return None

    monkeypatch.setattr(worker_module, "Database", state["database"])
    monkeypatch.setattr(worker_module, "RedisClient", redis)
    monkeypatch.setattr(worker_module, "verify_worker_connection", identity_ok)
    monkeypatch.setattr(worker_module, "IntegrationWorker", _Worker)
    monkeypatch.setattr(worker_module, "build_runtime", lambda *_: (object(), _Http()))
    return state


def _settings(monkeypatch: pytest.MonkeyPatch, **overrides: Any) -> None:
    settings = make_settings(
        database_url=API, worker_database_url=WORKER, redis_url=UNUSED_REDIS_URL, **overrides
    )
    monkeypatch.setattr(worker_module, "get_settings", lambda: settings)


async def test_disabled_priority_worker_is_never_built_or_verified(
    startup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    def never(*_: Any, **__: Any) -> Any:
        raise AssertionError("the priority loop must not be built when disabled")

    monkeypatch.setattr(worker_module, "PriorityLoop", never)
    _settings(monkeypatch)
    assert await worker_module._main() == 0
    assert startup["workers"] == [None]  # the integration worker runs without it


async def test_an_unverifiable_lock_timeout_refuses_to_start(
    startup: dict[str, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def unsafe(self: Any) -> DeadlockSafety:
        raise PrioritySafetyError("PRIORITY_LOCK_TIMEOUT_MS (1000 ms) must be strictly below ...")

    monkeypatch.setattr(PriorityLoop, "verify", unsafe)
    _settings(monkeypatch, priority_worker_enabled=True)
    assert await worker_module._main() == 2
    assert startup["workers"] == []  # nothing started
    assert startup["database"].disposed and startup["redis"][0].closed
    assert "Priority worker refused to start" in capsys.readouterr().out


async def test_a_verified_priority_loop_is_handed_to_the_worker(
    startup: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def safe(self: Any) -> DeadlockSafety:
        return DeadlockSafety(500, 1000.0, ("session",))

    monkeypatch.setattr(PriorityLoop, "verify", safe)
    _settings(monkeypatch, priority_worker_enabled=True)
    assert await worker_module._main() == 0
    [priority] = startup["workers"]
    assert isinstance(priority, PriorityLoop) and priority.lock_timeout_ms == 500
