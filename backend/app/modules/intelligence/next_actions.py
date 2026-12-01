"""Next actions read path (Sprint 5.2b): the suggested actions the priority
worker already stored, ranked across the organization. Read-only: nothing is
computed, marked or written here, and no rule / score is added.

SOURCES (exactly two, so no action can appear twice):
* ``company_priorities.summary -> 'actions'``: the rules' selection for the
  company (at most ``rules.PARAMETERS["max_actions"]``, its deals' actions
  included). Deal rows inside a company are NOT read: their actions are
  already part of the company's selection.
* ``opportunity_priorities.summary -> 'actions'`` of ORPHAN rows whose
  opportunity is still an open opportunity without a company. A row left over
  for a closed / moved / deleted opportunity is obsolete (the worker removes
  it) and contributes nothing.

USABLE results only: computed (``evaluated_at`` set), by the current model and
with the current summary format - i.e. freshness ``current``, ``dirty`` or
``expired`` (stale ones are included and LABELLED, decision D2). Every other
company / open orphan is counted in ``not_computed``. An action whose
opportunity no longer exists is dropped.

ORDER (deterministic, stable pagination): source tier, then urgency (the
stored ranks), then companies before orphan opportunities on a tie, then the
source's own stored ranking (``store.COMPANY_RANK_ORDER`` /
``OPPORTUNITY_RANK_ORDER``, which end in the entity id), then the action's
position in the stored list (already the rules' catalog order).

TWO statements per request, whatever the page size: the page, and one
statement for ``total`` + ``not_computed``. Every table is filtered by the
organization explicitly AND runs under Row-Level Security.
"""

import uuid
from collections.abc import Sequence
from datetime import datetime
from typing import Any

from sqlalchemy import (
    String,
    and_,
    case,
    cast,
    column,
    func,
    literal,
    or_,
    select,
    true,
    union_all,
)
from sqlalchemy.dialects.postgresql import JSONB, UUID
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql import Select

from app.core.exceptions import AppError
from app.modules.companies.models import Company
from app.modules.intelligence import store
from app.modules.intelligence.actions import ACTION_CATEGORIES, action_category, action_id
from app.modules.intelligence.rules import MODEL_VERSION
from app.modules.intelligence.schemas import (
    EvidenceRead,
    NextActionRead,
    NextActionSource,
    NextActionsPage,
)
from app.modules.opportunities.models import Opportunity, OpportunityStatus

_C = store._C
_O = store._O
_OPEN = OpportunityStatus.OPEN.value
_KIND_ORDER = {"company": 0, "opportunity": 1}


def validate_codes(codes: Sequence[str] | None) -> list[str]:
    """The requested action codes (repeatable query parameter), each from the
    catalog; an unknown code is a 422 with the supported codes listed."""
    if not codes:
        return []
    unknown = sorted({code for code in codes if code not in ACTION_CATEGORIES})
    if unknown:
        raise AppError(
            "Unsupported action code.",
            code="invalid_action_code",
            details={"unsupported": unknown, "supported": list(ACTION_CATEGORIES)},
        ).with_status(422)
    return sorted(set(codes))


def _usable(table: Any) -> Any:
    """Computed by the current model, current summary format: freshness is
    current / dirty / expired (store.*_freshness_sql: evaluated_at NULL =
    pending, other model = outdated_model)."""
    return and_(
        table.c.evaluated_at.is_not(None),
        table.c.model_version == MODEL_VERSION,
        table.c.summary["v"].as_integer() == store.SUMMARY_VERSION,
    )


def _company_source(
    organization_id: uuid.UUID, now: datetime, owner: uuid.UUID | None
) -> Select[Any]:
    actions = (
        func.jsonb_array_elements(_C.c.summary["actions"])
        .table_valued(column("value", JSONB), with_ordinality="ord")
        .render_derived(name="a")
    )
    rank = func.dense_rank().over(order_by=[_C.c[name] for name in store.COMPANY_RANK_ORDER])
    query = (
        select(
            literal("company").label("kind"),
            _C.c.company_id.label("source_id"),
            _C.c.tier,
            _C.c.urgency,
            _C.c.tier_rank,
            _C.c.urgency_rank,
            rank.label("source_pos"),
            store.company_freshness_sql(now).label("freshness"),
            (_C.c.failed_attempts > 0).label("refresh_failing"),
            _C.c.evaluated_at,
            _C.c.valid_until,
            Company.name.label("company_name"),
            actions.c.value.label("action"),
            actions.c.ord,
        )
        .select_from(_C)
        .join(
            Company,
            and_(Company.organization_id == _C.c.organization_id, Company.id == _C.c.company_id),
        )
        .join(actions, true())
        .where(_C.c.organization_id == organization_id, _usable(_C))
    )
    if owner is not None:
        query = query.where(Company.owner_user_id == owner)  # D7: the company's owner
    return query


def _orphan_source(
    organization_id: uuid.UUID, now: datetime, owner: uuid.UUID | None
) -> Select[Any]:
    actions = (
        func.jsonb_array_elements(_O.c.summary["actions"])
        .table_valued(column("value", JSONB), with_ordinality="ord")
        .render_derived(name="a")
    )
    rank = func.dense_rank().over(order_by=[_O.c[name] for name in store.OPPORTUNITY_RANK_ORDER])
    query = (
        select(
            literal("opportunity").label("kind"),
            _O.c.opportunity_id.label("source_id"),
            _O.c.tier,
            _O.c.urgency,
            _O.c.tier_rank,
            _O.c.urgency_rank,
            rank.label("source_pos"),
            # An orphan row's freshness is its own (company_freshness_sql's
            # four cases over the given table; there is no company row).
            store.company_freshness_sql(now, table=_O).label("freshness"),
            (_O.c.failed_attempts > 0).label("refresh_failing"),
            _O.c.evaluated_at,
            _O.c.valid_until,
            cast(None, String).label("company_name"),
            actions.c.value.label("action"),
            actions.c.ord,
        )
        .select_from(_O)
        .join(
            Opportunity,
            and_(
                Opportunity.organization_id == _O.c.organization_id,
                Opportunity.id == _O.c.opportunity_id,
            ),
        )
        .join(actions, true())
        .where(
            _O.c.organization_id == organization_id,
            _O.c.company_id.is_(None),
            Opportunity.company_id.is_(None),  # still an orphan ...
            Opportunity.status == _OPEN,  # ... and still open (else obsolete)
            _usable(_O),
        )
    )
    if owner is not None:
        query = query.where(Opportunity.owner_user_id == owner)  # D7: the opportunity's owner
    return query


def _actions_query(
    organization_id: uuid.UUID, now: datetime, owner: uuid.UUID | None, codes: list[str]
) -> Select[Any]:
    """Every listable action, with the names needed for the response."""
    union = union_all(
        _company_source(organization_id, now, owner), _orphan_source(organization_id, now, owner)
    ).subquery("u")
    action = union.c.action
    code = action["code"].astext
    entity_type = action["entity_type"].astext
    target = Opportunity.__table__.alias("target")
    query = (
        select(union, target.c.name.label("opportunity_name"))
        .select_from(union)
        .outerjoin(
            target,
            and_(
                entity_type == "opportunity",
                target.c.organization_id == organization_id,
                target.c.id == cast(action["entity_id"].astext, UUID(as_uuid=True)),
            ),
        )
        # An opportunity action whose opportunity no longer exists is dropped.
        .where(or_(entity_type != "opportunity", target.c.id.is_not(None)))
    )
    if codes:
        query = query.where(code.in_(codes))
    return query


def _order(query: Select[Any]) -> Select[Any]:
    sub = query.subquery("q")
    kind_order = case(*((sub.c.kind == kind, pos) for kind, pos in _KIND_ORDER.items()))
    return select(sub).order_by(
        sub.c.tier_rank,
        sub.c.urgency_rank,
        kind_order,
        sub.c.source_pos,
        sub.c.ord,
        sub.c.action["entity_id"].astext,
    )


def _not_computed(organization_id: uuid.UUID, owner: uuid.UUID | None) -> Any:
    """Companies and open orphan opportunities WITHOUT a usable result (no
    row, pending, other model or summary format). Each entity counts once:
    company_id / opportunity_id are unique per organization."""
    companies = (
        select(func.count())
        .select_from(Company)
        .outerjoin(
            _C, and_(_C.c.organization_id == Company.organization_id, _C.c.company_id == Company.id)
        )
        .where(Company.organization_id == organization_id, or_(_C.c.id.is_(None), ~_usable(_C)))
    )
    orphans = (
        select(func.count())
        .select_from(Opportunity)
        .outerjoin(
            _O,
            and_(
                _O.c.organization_id == Opportunity.organization_id,
                _O.c.opportunity_id == Opportunity.id,
                _O.c.company_id.is_(None),
            ),
        )
        .where(
            Opportunity.organization_id == organization_id,
            Opportunity.company_id.is_(None),
            Opportunity.status == _OPEN,
            or_(_O.c.id.is_(None), ~_usable(_O)),
        )
    )
    if owner is not None:
        companies = companies.where(Company.owner_user_id == owner)
        orphans = orphans.where(Opportunity.owner_user_id == owner)
    return companies.scalar_subquery() + orphans.scalar_subquery()


def _to_read(row: Any) -> NextActionRead:
    action = row.action
    code, entity_type = action["code"], action["entity_type"]
    entity_id = uuid.UUID(action["entity_id"])
    return NextActionRead(
        id=action_id(code, entity_type, entity_id),
        code=code,
        category=action_category(code),
        entity_type=entity_type,
        entity_id=entity_id,
        company_id=uuid.UUID(action["company_id"]) if action.get("company_id") else None,
        company_name=row.company_name,
        opportunity_name=row.opportunity_name,
        text=action["text"],
        reason=action["reason"],
        evidence=[EvidenceRead.model_validate(item) for item in action.get("evidence", [])],
        source=NextActionSource(
            type=row.kind,
            tier=row.tier,
            urgency=row.urgency,
            freshness=row.freshness,
            refresh_failing=row.refresh_failing,
            evaluated_at=row.evaluated_at,
            valid_until=row.valid_until,
        ),
    )


async def list_next_actions(
    session: AsyncSession,
    organization_id: uuid.UUID,
    now: datetime,
    *,
    page: int,
    page_size: int,
    owner_user_id: uuid.UUID | None = None,
    codes: Sequence[str] | None = None,
) -> NextActionsPage:
    """One page of next actions (two statements). The caller has verified
    access (companies + opportunities + signals read) and set the tenant."""
    wanted = validate_codes(codes)
    actions = _actions_query(organization_id, now, owner_user_id, wanted)
    rows = (
        await session.execute(_order(actions).limit(page_size).offset((page - 1) * page_size))
    ).all()
    counts = (
        await session.execute(
            select(
                select(func.count()).select_from(actions.subquery()).scalar_subquery(),
                _not_computed(organization_id, owner_user_id),
            )
        )
    ).one()
    return NextActionsPage(
        items=[_to_read(row) for row in rows],
        total=int(counts[0]),
        page=page,
        page_size=page_size,
        not_computed=int(counts[1]),
    )
