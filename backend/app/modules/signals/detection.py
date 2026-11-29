"""Applying the signals-v1 rules to the database (Sprint 4D-3).

Runs INSIDE the transaction (or CRM-record SAVEPOINT) that changed the data,
so a rollback also removes the signals and their events. Only rows with
``source = 'derived'`` are ever read or written here: manual signals are
never touched (and database CHECKs keep their evidence and
``last_observed_at`` empty).

Locking: a transaction-level advisory lock per company
(``revnex:signals:{org}:{company}``) serializes detection, always taken
AFTER the engagement lock (activity paths) or the opportunity row lock
(opportunity paths); detection never waits for those while holding it.

Pattern rules (one active signal per company and rule; partial unique index
``uq_buying_signals_active_pattern``) - the LATEST signal of the rule decides:
* none -> insert when detected;
* active, not expired -> refresh evidence / last_observed_at / expires_at when
  they changed; auto-resolve when no longer detected; supersede when the
  fixed facts (severity, confidence) would differ;
* active but expired -> when detected again: auto-resolve it
  (``superseded_after_expiry``) and insert a new episode;
* dismissed / resolved BY A USER and not yet past its expiry -> stay quiet;
  otherwise a new detection starts a new episode.
Event rules insert once per ``dedup_key`` (ON CONFLICT DO NOTHING).
Automatic changes write ``buying_signal_events`` rows, never audit events.
"""

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import inspect, select, text
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.activities.models import Activity
from app.modules.engagement.models import EngagementSnapshot
from app.modules.engagement.scoring import MODEL_VERSION as ENGAGEMENT_MODEL
from app.modules.opportunities.models import Opportunity
from app.modules.signals import rules
from app.modules.signals.models import (
    AutoResolveReason,
    BuyingSignal,
    BuyingSignalEvent,
    SignalEventType,
    SignalSource,
    SignalStatus,
)
from app.modules.signals.rules import ChangeRef, Detection, OpportunityState, Rule, SkipReason
from app.modules.signals.service import effective_status

_ACTIVITY_LOOKBACK = rules.ACTIVITY_WINDOW


async def _lock(session: AsyncSession, organization_id: uuid.UUID, company_id: uuid.UUID) -> None:
    await session.execute(
        text("SELECT pg_advisory_xact_lock(hashtextextended(:key, 0))"),
        {"key": f"revnex:signals:{organization_id}:{company_id}"},
    )


def _event(
    signal: BuyingSignal | uuid.UUID,
    organization_id: uuid.UUID,
    event_type: SignalEventType,
    now: datetime,
    *,
    actor_user_id: uuid.UUID | None = None,
    from_status: str | None = None,
    to_status: str | None = None,
    details: dict[str, Any] | None = None,
) -> BuyingSignalEvent:
    return BuyingSignalEvent(
        organization_id=organization_id,
        signal_id=signal if isinstance(signal, uuid.UUID) else signal.id,
        event_type=event_type.value,
        from_status=from_status,
        to_status=to_status,
        actor_user_id=actor_user_id,
        details=details or {},
        created_at=now,
    )


def _values(organization_id: uuid.UUID, company_id: uuid.UUID, d: Detection) -> dict[str, Any]:
    return {
        "organization_id": organization_id,
        "company_id": company_id,
        "opportunity_id": d.opportunity_id,
        "source": SignalSource.DERIVED.value,
        "signal_type": d.rule.value,
        "model_version": rules.MODEL_VERSION,
        "severity": d.severity,
        "confidence": d.confidence,
        "status": SignalStatus.ACTIVE.value,
        "reason": d.reason,
        "evidence": d.evidence,
        "observed_at": d.observed_at,
        "last_observed_at": d.last_observed_at,
        "expires_at": d.expires_at,
        "dedup_key": d.dedup_key,
    }


async def _insert(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_id: uuid.UUID,
    detection: Detection,
    now: datetime,
    actor_user_id: uuid.UUID | None,
) -> uuid.UUID | None:
    """Insert a derived signal (+ ``detected`` event). Event rules are
    idempotent: a ``dedup_key`` that already exists inserts nothing."""
    statement = pg_insert(BuyingSignal).values(_values(organization_id, company_id, detection))
    if detection.dedup_key is not None:
        statement = statement.on_conflict_do_nothing(
            index_elements=[BuyingSignal.organization_id, BuyingSignal.dedup_key]
        )
    signal_id: uuid.UUID | None = await session.scalar(statement.returning(BuyingSignal.id))
    if signal_id is None:
        return None  # the same event was already recorded (replay / retry)
    session.add(
        _event(
            signal_id,
            organization_id,
            SignalEventType.DETECTED,
            now,
            actor_user_id=actor_user_id,
            to_status=SignalStatus.ACTIVE.value,
            details={"model_version": rules.MODEL_VERSION, "rule": detection.rule.value},
        )
    )
    await session.flush()
    return signal_id


def _auto_resolve(
    session: AsyncSession,
    signal: BuyingSignal,
    reason: AutoResolveReason,
    now: datetime,
    actor_user_id: uuid.UUID | None,
) -> None:
    """System resolution (status_changed_by_user_id stays NULL: no user did
    it; the event names the user whose change caused it, if any)."""
    from_status = signal.status
    signal.status = SignalStatus.RESOLVED.value
    signal.status_changed_at = now
    signal.status_changed_by_user_id = None
    signal.status_reason = f"Automatically resolved: {reason.value.replace('_', ' ')}"
    session.add(
        _event(
            signal,
            signal.organization_id,
            SignalEventType.AUTO_RESOLVED,
            now,
            actor_user_id=actor_user_id,
            from_status=from_status,
            to_status=SignalStatus.RESOLVED.value,
            details={"reason_code": reason.value},
        )
    )


async def _apply_pattern(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_id: uuid.UUID,
    rule: Rule,
    detection: Detection | None,
    *,
    gone: AutoResolveReason,
    now: datetime,
    actor_user_id: uuid.UUID | None,
) -> None:
    latest = await session.scalar(
        select(BuyingSignal)
        .where(
            BuyingSignal.organization_id == organization_id,
            BuyingSignal.company_id == company_id,
            BuyingSignal.source == SignalSource.DERIVED.value,
            BuyingSignal.signal_type == rule.value,
        )
        .order_by(BuyingSignal.created_at.desc(), BuyingSignal.id.desc())
        .limit(1)
        .with_for_update()
    )
    if latest is None:
        if detection is not None:
            await _insert(session, organization_id, company_id, detection, now, actor_user_id)
        return
    state = effective_status(latest.status, latest.expires_at, now)
    # Active with a user as last status changer = a user REACTIVATED it: that
    # decision is kept until its expiry (never auto-resolved; review F3).
    reactivated_by_user = latest.status_changed_by_user_id is not None
    if state == "active":
        if detection is None:
            if not reactivated_by_user:
                _auto_resolve(session, latest, gone, now, actor_user_id)
        elif (latest.severity, latest.confidence) != (detection.severity, detection.confidence):
            # Facts are immutable: a different severity/confidence is a new signal.
            _auto_resolve(session, latest, AutoResolveReason.SUPERSEDED, now, actor_user_id)
            await session.flush()  # free the "one active" slot first
            await _insert(session, organization_id, company_id, detection, now, actor_user_id)
        elif (latest.evidence, latest.last_observed_at) != (
            detection.evidence,
            detection.last_observed_at,
        ) or (detection.refresh_extends_expiry and latest.expires_at != detection.expires_at):
            details = {
                "last_observed_at": {
                    "from": latest.last_observed_at.isoformat()
                    if latest.last_observed_at
                    else None,
                    "to": detection.last_observed_at.isoformat()
                    if detection.last_observed_at
                    else None,
                },
                "expires_at": {
                    "from": latest.expires_at.isoformat() if latest.expires_at else None,
                    "to": detection.expires_at.isoformat(),
                },
            }
            latest.evidence = detection.evidence
            latest.last_observed_at = detection.last_observed_at
            if detection.refresh_extends_expiry:
                latest.expires_at = detection.expires_at
            else:  # engagement_rising: expiry stays detection + 30 days
                details["expires_at"]["to"] = details["expires_at"]["from"]
            session.add(
                _event(
                    latest,
                    organization_id,
                    SignalEventType.REFRESHED,
                    now,
                    actor_user_id=actor_user_id,
                    details=details,
                )
            )
        await session.flush()
        return
    if detection is None:
        return
    if state == "expired":
        _auto_resolve(
            session, latest, AutoResolveReason.SUPERSEDED_AFTER_EXPIRY, now, actor_user_id
        )
        await session.flush()
        await _insert(session, organization_id, company_id, detection, now, actor_user_id)
        return
    # Dismissed / resolved: a USER's decision keeps the rule quiet until the
    # signal's expiry; after that (or after an automatic resolution) a new
    # detection is a new episode.
    closed_by_user = latest.status_changed_by_user_id is not None
    still_running = latest.expires_at is not None and latest.expires_at > now
    if closed_by_user and still_running:
        return
    await _insert(session, organization_id, company_id, detection, now, actor_user_id)


# --- activity patterns + engagement ------------------------------------------------------------


async def _activity_facts(
    session: AsyncSession, organization_id: uuid.UUID, company_id: uuid.UUID, now: datetime
) -> list[rules.ActivityFact]:
    rows = await session.execute(
        select(Activity.id, Activity.occurred_at, Activity.activity_type, Activity.direction).where(
            Activity.organization_id == organization_id,
            Activity.company_id == company_id,
            Activity.activity_type.in_(("call", "email", "meeting")),
            Activity.occurred_at > now - _ACTIVITY_LOOKBACK,
            Activity.occurred_at <= now,
        )
    )
    return [rules.ActivityFact(r[0], r[1], r[2], r[3]) for r in rows]


def _snapshot_fact(snapshot: EngagementSnapshot | None) -> rules.SnapshotFact | None:
    if snapshot is None:
        return None
    confidence = snapshot.coverage.get("confidence") if snapshot.coverage else None
    return rules.SnapshotFact(
        snapshot.id,
        snapshot.status,
        snapshot.score,
        snapshot.category,
        confidence if isinstance(confidence, str) else None,
        snapshot.computed_at,
    )


async def detect_engagement_rising(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_id: uuid.UUID,
    *,
    now: datetime,
    actor_user_id: uuid.UUID | None = None,
    locked: bool = False,
) -> None:
    if not locked:
        await _lock(session, organization_id, company_id)

    def latest(before: datetime | None) -> Any:
        query = select(EngagementSnapshot).where(
            EngagementSnapshot.organization_id == organization_id,
            EngagementSnapshot.company_id == company_id,
            EngagementSnapshot.model_version == ENGAGEMENT_MODEL,
        )
        if before is not None:
            query = query.where(EngagementSnapshot.computed_at <= before)
        return query.order_by(
            EngagementSnapshot.computed_at.desc(), EngagementSnapshot.id.desc()
        ).limit(1)

    current = _snapshot_fact(await session.scalar(latest(None)))
    past = _snapshot_fact(await session.scalar(latest(rules.engagement_cutoff(now))))
    detection = rules.detect_engagement_rising(current, past, now)
    await _apply_pattern(
        session,
        organization_id,
        company_id,
        Rule.ENGAGEMENT_RISING,
        detection,
        gone=AutoResolveReason.NO_LONGER_RISING,
        now=now,
        actor_user_id=actor_user_id,
    )


async def detect_company_signals(
    session: AsyncSession,
    organization_id: uuid.UUID,
    company_ids: Iterable[uuid.UUID | None],
    *,
    actor_user_id: uuid.UUID | None,
    now: datetime | None = None,
) -> None:
    """After activities changed (and engagement was re-snapshotted): the
    activity patterns and engagement_rising of every affected company."""
    now = now or datetime.now(UTC)
    for company_id in sorted({c for c in company_ids if c is not None}, key=str):
        await _lock(session, organization_id, company_id)
        facts = await _activity_facts(session, organization_id, company_id, now)
        for rule, detect in (
            (Rule.INBOUND_INTEREST, rules.detect_inbound_interest),
            (Rule.MEETING_MOMENTUM, rules.detect_meeting_momentum),
        ):
            await _apply_pattern(
                session,
                organization_id,
                company_id,
                rule,
                detect(facts, now),
                gone=AutoResolveReason.EVIDENCE_REMOVED,
                now=now,
                actor_user_id=actor_user_id,
            )
        await detect_engagement_rising(
            session,
            organization_id,
            company_id,
            now=now,
            actor_user_id=actor_user_id,
            locked=True,
        )


# --- opportunities ---------------------------------------------------------------------------


def opportunity_state(opportunity: Opportunity) -> OpportunityState:
    return OpportunityState(
        opportunity.status, opportunity.probability, opportunity.amount, opportunity.currency
    )


async def detect_opportunity_signals(
    session: AsyncSession,
    opportunity: Opportunity,
    *,
    before: OpportunityState | None,
    change: ChangeRef | None,
    actor_user_id: uuid.UUID | None,
    now: datetime | None = None,
) -> list[SkipReason]:
    """new_opportunity (every write path; idempotent by key), the probability
    and value transitions (only with ``before`` + a stable ``change``), and
    auto-resolution of the deal's derived signals once it is won or lost.
    Returns skip reasons (e.g. no stable CRM version) for diagnostics."""
    now = now or datetime.now(UTC)
    if "created_at" in inspect(opportunity).unloaded:
        # Just inserted: created_at is a database default, load it.
        await session.refresh(opportunity, attribute_names=["created_at"])
    organization_id = opportunity.organization_id
    company_id = opportunity.company_id
    skipped: list[SkipReason] = []
    if company_id is not None:
        await _lock(session, organization_id, company_id)
        found: list[Detection] = []
        new = rules.detect_new_opportunity(
            opportunity.id,
            status=opportunity.status,
            source=opportunity.source,
            created_at=opportunity.created_at,
            external_created_at=opportunity.external_created_at,
            now=now,
        )
        if new is not None:
            found.append(new)
        if before is not None and change is not None:
            transitions, skipped = rules.detect_opportunity_changes(
                opportunity.id, before, opportunity_state(opportunity), change, now
            )
            found.extend(transitions)
        for detection in found:
            await _insert(session, organization_id, company_id, detection, now, actor_user_id)
    if opportunity.status != "open":
        rows = await session.scalars(
            select(BuyingSignal)
            .where(
                BuyingSignal.organization_id == organization_id,
                BuyingSignal.opportunity_id == opportunity.id,
                BuyingSignal.source == SignalSource.DERIVED.value,
                BuyingSignal.status == SignalStatus.ACTIVE.value,
            )
            .with_for_update()
        )
        for signal in rows:
            _auto_resolve(session, signal, AutoResolveReason.OPPORTUNITY_CLOSED, now, actor_user_id)
        await session.flush()
    return skipped
