"""Buying signals (Sprint 4D-2): lifecycle table, expiry, request validation, audit labels."""

import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from pydantic import ValidationError

from app.modules.audit.models import AuditEvent
from app.modules.audit.service import AuditEventType
from app.modules.signals import service
from app.modules.signals.models import (
    LIFECYCLE_COLUMNS,
    MANUAL_TYPES,
    REFRESH_COLUMNS,
    BuyingSignal,
)
from app.modules.signals.rules import Rule
from app.modules.signals.schemas import SignalAction, SignalCreate, SignalReactivate

NOW = datetime(2026, 11, 29, 12, 0, tzinfo=UTC)


# --- effective status (expiry is computed, never stored) ---------------------------------


@pytest.mark.parametrize(
    ("status", "expires_at", "expected"),
    [
        ("active", None, "active"),
        ("active", NOW + timedelta(seconds=1), "active"),
        ("active", NOW, "expired"),  # the boundary itself counts as expired
        ("active", NOW - timedelta(days=1), "expired"),
        ("dismissed", NOW - timedelta(days=1), "dismissed"),  # only ACTIVE can expire
        ("resolved", NOW - timedelta(days=1), "resolved"),
    ],
)
def test_effective_status(status: str, expires_at: datetime | None, expected: str) -> None:
    assert service.effective_status(status, expires_at, NOW) == expected


@pytest.mark.parametrize(
    ("action", "allowed"),
    [
        ("dismiss", {"active", "expired"}),
        ("resolve", {"active", "expired"}),
        ("reactivate", {"dismissed", "resolved", "expired"}),
    ],
)
def test_transition_table(action: str, allowed: set[str]) -> None:
    assert service.allowed_from(action) == allowed
    every = {"active", "expired", "dismissed", "resolved"}
    # e.g. dismissing a dismissed signal, resolving a dismissed one, reactivating an active one
    assert not (every - allowed) & service.allowed_from(action)


def test_lifecycle_columns_match_the_migration_grant() -> None:
    import importlib.util

    path = Path(__file__).parents[1] / "alembic" / "versions" / "20261129_0011_buying_signals.py"
    spec = importlib.util.spec_from_file_location("migration_0011", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert tuple(LIFECYCLE_COLUMNS) == tuple(migration.LIFECYCLE_COLUMNS)
    assert set(LIFECYCLE_COLUMNS) < {c.name for c in BuyingSignal.__table__.columns}


def test_refresh_columns_match_the_0012_grant() -> None:
    import importlib.util

    path = (
        Path(__file__).parents[1]
        / "alembic"
        / "versions"
        / "20261129_0012_deterministic_signals.py"
    )
    spec = importlib.util.spec_from_file_location("migration_0012", path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    assert (
        tuple(REFRESH_COLUMNS)
        == tuple(migration.REFRESH_COLUMNS)
        == ("evidence", "last_observed_at")
    )
    assert tuple(migration.DERIVED_TYPES) == tuple(r.value for r in Rule)
    assert tuple(migration.MANUAL_TYPES) == MANUAL_TYPES


# --- request validation ------------------------------------------------------------------


def _create(**fields: Any) -> SignalCreate:
    return SignalCreate.model_validate({"signal_type": "budget_confirmed", "reason": "x", **fields})


def test_create_defaults() -> None:
    signal = _create(reason="  CFO confirmed budget  ")
    assert signal.reason == "CFO confirmed budget"
    assert (signal.severity, signal.confidence) == ("medium", "medium")
    assert signal.observed_at is None and signal.expires_at is None and signal.evidence_url is None


@pytest.mark.parametrize(
    "fields",
    [
        {"reason": "   "},
        {"reason": "x" * 501},
        {"signal_type": "inbound_interest"},  # 4D-3 rule names are not manual types
        {"severity": "critical"},
        {"confidence": "0.9"},
        {"evidence_url": "javascript:alert(1)"},
        {"evidence_url": "ftp://files.example.com/a"},
        {"evidence_url": "https://" + "a" * 2050},
        {"observed_at": (datetime.now(UTC) + timedelta(hours=1)).isoformat()},
        {"observed_at": "2026-11-28T10:00:00"},  # no timezone
        {"expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()},
        {
            "observed_at": (datetime.now(UTC) - timedelta(days=1)).isoformat(),
            "expires_at": (datetime.now(UTC) - timedelta(days=2)).isoformat(),
        },
        # Derived-only / server-owned fields can never be sent.
        {"source": "derived"},
        {"model_version": "signals-v1"},
        {"evidence": {"x": 1}},
        {"dedup_key": "k"},
        {"status": "dismissed"},
    ],
)
def test_create_rejects(fields: dict[str, Any]) -> None:
    with pytest.raises(ValidationError):
        _create(**fields)


def test_create_accepts_http_evidence_and_small_clock_skew() -> None:
    signal = _create(
        evidence_url="https://acme.com/press?id=1",
        observed_at=(datetime.now(UTC) + timedelta(minutes=2)).isoformat(),
    )
    assert signal.evidence_url == "https://acme.com/press?id=1"


@pytest.mark.parametrize(
    ("model", "fields"),
    [
        (SignalAction, {"severity": "low"}),
        (SignalAction, {"expires_at": "2027-01-01T00:00:00Z"}),  # only reactivate renews
        (SignalAction, {"reason": "x" * 501}),
        (SignalReactivate, {"expires_at": "2020-01-01T00:00:00Z"}),
        (SignalReactivate, {"signal_type": "other"}),
    ],
)
def test_action_bodies_are_lifecycle_only(
    model: type[SignalAction], fields: dict[str, Any]
) -> None:
    with pytest.raises(ValidationError):
        model.model_validate(fields)


def test_action_reason_blank_becomes_none() -> None:
    assert SignalAction.model_validate({"reason": "   "}).reason is None


# --- audit metadata: labels only ---------------------------------------------------------


class _Session:
    def __init__(self) -> None:
        self.added: list[Any] = []

    def add(self, row: Any) -> None:
        self.added.append(row)


def test_audit_metadata_never_contains_reason_or_url() -> None:
    signal = BuyingSignal(
        id=uuid.uuid4(),
        organization_id=uuid.uuid4(),
        company_id=uuid.uuid4(),
        source="manual",
        signal_type="funding",
        severity="high",
        confidence="low",
        reason="Secret board decision: raising 10M from Jane Doe",
        evidence_url="https://example.com/doc?token=abc123",
    )
    ctx = SimpleNamespace(user_id=uuid.uuid4(), organization_id=signal.organization_id)
    session = _Session()
    service._audit(session, ctx, AuditEventType.SIGNAL_CREATED, signal, has_evidence_url=True)  # type: ignore[arg-type]
    (event,) = session.added
    assert isinstance(event, AuditEvent)
    assert event.event_metadata == {
        "signal_type": "funding",
        "source": "manual",
        "severity": "high",
        "confidence": "low",
        "has_evidence_url": True,
    }
    flat = repr(event.event_metadata)
    assert "Jane" not in flat and "token" not in flat and "example.com" not in flat
