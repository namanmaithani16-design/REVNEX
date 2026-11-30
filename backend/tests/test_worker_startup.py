"""Worker startup and the API/worker connection guards (Sprint 4E-3b.2b).

No database or Redis is contacted: the worker's ``Database`` and ``RedisClient``
are replaced by recorders, and the guards run against a fake DBAPI connection.
"""

import logging
from typing import Any, ClassVar

import pytest
from sqlalchemy import event

import app.worker as worker_module
from app.db import session as session_module
from app.db.session import Database, UnsafeDatabaseRoleError
from app.db.worker_identity import DISCOVERY_FUNCTION, WORKER_ROLE, WorkerIdentityError
from tests.conftest import UNUSED_REDIS_URL, make_settings

API = "postgresql+asyncpg://revnex_app:a-long-enough-password-123@db.example:5432/revnex"
WORKER = f"postgresql+asyncpg://{WORKER_ROLE}:another-long-password-456@db.example:5432/revnex"
SECRETS = ("a-long-enough-password-123", "another-long-password-456")


# --- the connection guards ------------------------------------------------------------


class _FakeCursor:
    def __init__(self, connection: "_FakeConnection") -> None:
        self.connection = connection

    def execute(self, sql: str) -> None:
        self.connection.executed.append(sql)

    def fetchone(self) -> tuple[str | None]:
        return (self.connection.answers[len(self.connection.executed) - 1],)

    def close(self) -> None:
        pass


class _FakeConnection:
    """Answers the n-th guard query with ``answers[n]`` (None = nothing wrong)."""

    def __init__(self, *answers: str | None) -> None:
        self.answers = answers
        self.executed: list[str] = []

    def cursor(self) -> _FakeCursor:
        return _FakeCursor(self)


def test_the_guard_uses_the_worker_identity_names() -> None:
    # session.py cannot import worker_identity.py (that module imports it).
    assert session_module._WORKER_ROLE == WORKER_ROLE
    assert session_module._DISCOVERY_FUNCTION == DISCOVERY_FUNCTION
    assert f"rolname = '{WORKER_ROLE}'" in session_module._API_ONLY_CHECK
    assert f"the worker login {WORKER_ROLE}'" in session_module._API_ONLY_CHECK
    assert f"'{DISCOVERY_FUNCTION}'" in session_module._API_ONLY_CHECK


def test_the_api_guard_refuses_the_worker_identity() -> None:
    connection = _FakeConnection(None, "is (or can become) the worker login revnex_worker")
    with pytest.raises(UnsafeDatabaseRoleError, match="worker login revnex_worker"):
        session_module._reject_unsafe_api_role(connection, None)
    assert connection.executed == [session_module._PRIVILEGE_CHECK, session_module._API_ONLY_CHECK]


def test_the_api_guard_refuses_discovery_execute_rights() -> None:
    connection = _FakeConnection(None, "may run the cross-tenant priority discovery")
    with pytest.raises(UnsafeDatabaseRoleError, match="cross-tenant priority discovery"):
        session_module._reject_unsafe_api_role(connection, None)


def test_the_api_guard_still_runs_the_privilege_check_first() -> None:
    connection = _FakeConnection("is (or can become) a superuser", None)
    with pytest.raises(UnsafeDatabaseRoleError, match="superuser"):
        session_module._reject_unsafe_api_role(connection, None)
    assert connection.executed == [session_module._PRIVILEGE_CHECK]


def test_a_restricted_api_login_passes_both_checks() -> None:
    connection = _FakeConnection(None, None)
    session_module._reject_unsafe_api_role(connection, None)
    assert len(connection.executed) == 2


def test_the_worker_guard_is_the_unchanged_privilege_check() -> None:
    passing = _FakeConnection(None)
    session_module._reject_privileged_role(passing, None)
    assert passing.executed == [session_module._PRIVILEGE_CHECK]  # no API-only check
    with pytest.raises(UnsafeDatabaseRoleError, match="bypass row-level security"):
        session_module._reject_privileged_role(
            _FakeConnection("can bypass row-level security"), None
        )


def test_guard_messages_are_neutral(caplog: pytest.LogCaptureFixture) -> None:
    with (
        caplog.at_level(logging.CRITICAL, logger="app.db.session"),
        pytest.raises(UnsafeDatabaseRoleError) as caught,
    ):
        session_module._reject_privileged_role(_FakeConnection("can create roles"), None)
    assert str(caught.value) == "The database role can create roles."
    assert "DATABASE_URL" not in str(caught.value)
    assert "DATABASE_URL" not in caplog.text and "the database role can create roles" in caplog.text


async def test_each_pool_gets_its_own_guard_and_url() -> None:
    settings = make_settings(database_url=API, worker_database_url=WORKER)
    api = Database.from_settings(settings)
    worker = Database.from_settings(settings, worker=True)
    try:
        assert api.engine.url.username == "revnex_app"
        assert worker.engine.url.username == WORKER_ROLE
        api_engine, worker_engine = api.engine.sync_engine, worker.engine.sync_engine
        assert event.contains(api_engine, "connect", session_module._reject_unsafe_api_role)
        assert not event.contains(api_engine, "connect", session_module._reject_privileged_role)
        assert event.contains(worker_engine, "connect", session_module._reject_privileged_role)
        assert not event.contains(worker_engine, "connect", session_module._reject_unsafe_api_role)
    finally:
        await api.dispose()
        await worker.dispose()


def test_the_worker_pool_never_falls_back_to_database_url() -> None:
    with pytest.raises(ValueError, match="WORKER_DATABASE_URL is not set"):
        Database.from_settings(make_settings(database_url=API), worker=True)


# --- the worker's _main() ---------------------------------------------------------------


class _RecordingDatabase:
    """Stands in for ``app.worker.Database``: records every pool the worker builds."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.disposed = False

    def from_settings(self, _settings: Any, **kwargs: Any) -> "_RecordingDatabase":
        self.calls.append(kwargs)
        return self

    async def dispose(self) -> None:
        self.disposed = True


class _RecordingRedis:
    instances: ClassVar[list["_RecordingRedis"]] = []

    def __init__(self, client: Any) -> None:
        self.client = client
        self.closed = False
        _RecordingRedis.instances.append(self)

    async def close(self) -> None:
        self.closed = True


@pytest.fixture
def started(monkeypatch: pytest.MonkeyPatch) -> Any:
    """``await started(worker_database_url=...)`` -> (exit code, database, redis)."""
    database = _RecordingDatabase()
    _RecordingRedis.instances = []
    monkeypatch.setattr(worker_module, "Database", database)
    monkeypatch.setattr(worker_module, "RedisClient", _RecordingRedis)

    async def _start(**overrides: Any) -> tuple[int, _RecordingDatabase, _RecordingRedis]:
        settings = make_settings(database_url=API, redis_url=UNUSED_REDIS_URL, **overrides)
        monkeypatch.setattr(worker_module, "get_settings", lambda: settings)
        code = await worker_module._main()
        [redis] = _RecordingRedis.instances
        return code, database, redis

    return _start


async def test_without_a_worker_url_the_worker_exits_2_without_any_database(
    started: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    code, database, redis = await started()
    logged = capsys.readouterr().out
    assert code == 2
    assert database.calls == []  # no pool at all, so never one from DATABASE_URL
    assert redis.closed
    assert "WORKER_DATABASE_URL is not set" in logged


async def test_the_api_login_as_worker_url_is_refused_before_connecting(
    started: Any, capsys: pytest.CaptureFixture[str]
) -> None:
    code, database, redis = await started(worker_database_url=API)
    logged = capsys.readouterr().out
    assert code == 2
    assert database.calls == []
    assert redis.closed
    assert f"must connect as '{WORKER_ROLE}'" in logged
    assert not any(secret in logged for secret in SECRETS)


async def test_a_wrong_live_worker_login_is_refused(
    started: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def wrong_identity(_database: Any) -> None:
        raise WorkerIdentityError(f"The worker connected as 'revnex_app', not '{WORKER_ROLE}'.")

    monkeypatch.setattr(worker_module, "verify_worker_connection", wrong_identity)
    code, database, redis = await started(worker_database_url=WORKER)
    logged = capsys.readouterr().out
    assert code == 2
    assert database.calls == [{"worker": True}]  # the worker pool only, from WORKER_DATABASE_URL
    assert database.disposed and redis.closed
    assert "connected as 'revnex_app'" in logged


async def test_a_privileged_or_unreachable_login_is_refused_without_details(
    started: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def unsafe(_database: Any) -> None:
        raise UnsafeDatabaseRoleError(f"The database role is a superuser {SECRETS[1]}")

    monkeypatch.setattr(worker_module, "verify_worker_connection", unsafe)
    code, database, redis = await started(worker_database_url=WORKER)
    logged = capsys.readouterr().out
    assert code == 2
    assert database.calls == [{"worker": True}]
    assert database.disposed and redis.closed
    assert "Worker database login refused: UnsafeDatabaseRoleError" in logged
    assert not any(secret in logged for secret in SECRETS)  # only the type is logged
