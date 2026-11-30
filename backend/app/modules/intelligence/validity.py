"""Validity of a stored priority-v1 result (Sprint 4E-3b.2): ``next_change_at``.

Pure and deterministic: no database, network, filesystem or clock. Given the
SAME facts the rules were evaluated with at ``now``, it returns the earliest
instant at which re-loading those facts and re-evaluating COULD give a
different result (tier, levels, reasons and their text, actions, ranking
keys, summary). A stored result is valid for ``now <= t < next_change_at``.

It deliberately errs EARLY: every boundary of every time-based comparison is a
candidate, whether or not that branch decides the current result. An early
boundary only costs a recompute; a late one would present a stale result as
current. The result is capped at ``MAX_VALIDITY`` (24 hours), which is also
the database's ``validity_window`` CHECK.

Changes that come from WRITES (new activities, signals, snapshots, edited
records, threshold moves) are not time-based: they mark the row dirty.

Boundaries, mapped to ``rules.py`` and the loader in ``service.py`` ("+1us":
the comparison is strict, so the result changes one microsecond after):

* U1-U7 + texts, days_overdue, A2/A4/A5: today = now.date() (UTC)
  -> next UTC midnight, when any open opportunity has a close date
* U4 closing soon without activity: last >= now - 30 days -> last + 30 days + 1us
* U8 stalled high probability: last >= now - 21 days -> last + 21 days + 1us
* E4 engagement possibly stale: as_of < now - 48 hours -> as_of + 48 hours + 1us
* E4 / L6 counted activity in the 90-day window: occurred_at > now - 90 days
  -> last_completed_at + 90 days
* S1 / L5 effective signal: expires_at > now -> expires_at
* A7 review_signal: expires_at - now <= 3 days -> expires_at - 3 days
* L3 / L6 "done" filters (incl. the next meeting): occurred_at <= now
  -> each next FUTURE counted activity

"last" is max(opportunity.last_activity_at, company last_completed_at), per
opportunity, exactly as the rules combine them.
"""

import uuid
from collections.abc import Iterable, Mapping
from datetime import UTC, datetime, time, timedelta

from app.modules.intelligence import rules

MAX_VALIDITY = timedelta(hours=24)
_EPSILON = timedelta(microseconds=1)
_PARAMETERS = rules.PARAMETERS
_RECENT = timedelta(days=_PARAMETERS["recent_activity_days"])
_STALLED = timedelta(days=_PARAMETERS["stalled_activity_days"])
_STALE_AFTER = timedelta(hours=_PARAMETERS["stale_after_hours"])
_WINDOW = timedelta(days=_PARAMETERS["engagement_window_days"])
_EXPIRY_WARNING = timedelta(days=_PARAMETERS["signal_expiry_warning_days"])

# Every time-based rules parameter, and how it is handled here (a test fails
# when rules.PARAMETERS gains a time parameter that is not listed).
TIME_PARAMETERS: dict[str, str] = {
    "close_soon_days": "date-based: next UTC midnight",
    "close_quarter_days": "date-based: next UTC midnight",
    "recent_activity_days": "last + 30 days + 1us",
    "stalled_activity_days": "last + 21 days + 1us",
    "stale_after_hours": "as_of + 48 hours + 1us",
    "engagement_window_days": "last_completed_at + 90 days",
    "signal_expiry_warning_days": "expires_at - 3 days",
}


def _utc(value: datetime) -> datetime:
    if value.tzinfo is None or value.utcoffset() is None:
        raise ValueError("naive datetimes are not allowed; pass timezone-aware values")
    return value.astimezone(UTC)


def next_utc_midnight(now: datetime) -> datetime:
    """The first instant of the next UTC day (when ``now.date()`` changes)."""
    today = _utc(now).date()
    return datetime.combine(today + timedelta(days=1), time.min, tzinfo=UTC)


def next_change_at(
    now: datetime,
    *,
    opportunities: Iterable[rules.OpportunityFacts] = (),
    signals: Iterable[rules.SignalFacts] = (),
    activity: rules.ActivityFacts | None = None,
    snapshot: rules.SnapshotFacts | None = None,
    next_company_activity_at: datetime | None = None,
    next_opportunity_activity_at: Mapping[uuid.UUID, datetime] | None = None,
) -> datetime:
    """The earliest instant after ``now`` at which the result of a company
    group (its company and open opportunities) or of one orphan opportunity
    (``activity`` None) could change by the passage of time alone. Aware UTC,
    at most ``now + MAX_VALIDITY``. Naive datetimes are rejected."""
    now = _utc(now)
    candidates: list[datetime] = [now + MAX_VALIDITY]
    upcoming_by_opportunity = next_opportunity_activity_at or {}
    company_last = (
        _utc(activity.last_completed_at)
        if activity is not None and activity.last_completed_at is not None
        else None
    )
    open_opportunities = [o for o in opportunities if o.status == "open"]
    if any(o.expected_close_date is not None for o in open_opportunities):
        candidates.append(next_utc_midnight(now))
    for opportunity in open_opportunities:
        present = [_utc(v) for v in (opportunity.last_activity_at, company_last) if v is not None]
        if present:
            last = max(present)
            candidates.append(last + _RECENT + _EPSILON)  # U4
            candidates.append(last + _STALLED + _EPSILON)  # U8
        future = upcoming_by_opportunity.get(opportunity.id)
        if future is not None:
            candidates.append(_utc(future))  # L3 done filter
    if snapshot is not None:
        candidates.append(_utc(snapshot.as_of) + _STALE_AFTER + _EPSILON)  # E4
    if company_last is not None:
        candidates.append(company_last + _WINDOW)  # 90-day window (L6)
    if next_company_activity_at is not None:
        candidates.append(_utc(next_company_activity_at))  # L6 done filters
    if activity is not None and activity.next_meeting_at is not None:
        candidates.append(_utc(activity.next_meeting_at))  # also a future counted activity
    for signal in signals:
        if signal.status != "active" or signal.expires_at is None:
            continue  # inactive: never effective again by time alone; no expiry: never expires
        expires = _utc(signal.expires_at)
        candidates.append(expires)  # S1
        candidates.append(expires - _EXPIRY_WARNING)  # A7
    return min(c for c in candidates if c > now)
