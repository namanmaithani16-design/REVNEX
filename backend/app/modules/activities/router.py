"""/api/v1/activities endpoints (organization from the X-Organization-ID header).

One list endpoint serves every timeline: organization-wide, or filtered by
company / contact / lead / opportunity.
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Response, status
from pydantic import AwareDatetime

from app.db.session import DbSession
from app.modules.activities import service
from app.modules.activities.models import ActivitySource, ActivityType
from app.modules.activities.schemas import (
    ActivityCreate,
    ActivityRead,
    ActivitySort,
    ActivityUpdate,
)
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS, Page, PageParams, page_params

router = APIRouter(prefix="/activities", tags=["activities"])

ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.ACTIVITIES_READ))]
CreateCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.ACTIVITIES_CREATE))
]
UpdateCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.ACTIVITIES_UPDATE_OWN))
]
DeleteCtx = Annotated[
    OrganizationContext, Depends(require_permission(Permission.ACTIVITIES_DELETE_OWN))
]

_WRITE_ERRORS: dict[int | str, dict[str, str]] = {
    **ORG_SCOPED_ERRORS,
    422: {"description": "Validation error, inconsistent links, or a linked record not found"},
}


@router.post(
    "",
    response_model=ActivityRead,
    status_code=status.HTTP_201_CREATED,
    summary="Log a call, meeting, email or note (always source=manual)",
    responses=_WRITE_ERRORS,
)
async def create_activity(data: ActivityCreate, ctx: CreateCtx, session: DbSession) -> ActivityRead:
    return ActivityRead.model_validate(await service.create_activity(session, ctx, data))


@router.get(
    "",
    response_model=Page[ActivityRead],
    summary="Timeline: newest first; filter by type, links, owner, source, dates, text",
    responses=ORG_SCOPED_ERRORS,
)
async def list_activities(
    ctx: ReadCtx,
    session: DbSession,
    paging: Annotated[PageParams, Depends(page_params)],
    q: Annotated[
        str | None, Query(max_length=200, description="Search title and description")
    ] = None,
    activity_type: Annotated[
        list[ActivityType] | None, Query(description="One or more types")
    ] = None,
    source: ActivitySource | None = None,
    owner_user_id: uuid.UUID | None = None,
    company_id: uuid.UUID | None = None,
    contact_id: uuid.UUID | None = None,
    lead_id: uuid.UUID | None = None,
    opportunity_id: uuid.UUID | None = None,
    occurred_from: Annotated[
        AwareDatetime | None, Query(description="Inclusive; must include a timezone")
    ] = None,
    occurred_to: Annotated[
        AwareDatetime | None, Query(description="Inclusive; must include a timezone")
    ] = None,
    sort: ActivitySort = "-occurred_at",
) -> Page[ActivityRead]:
    items, total = await service.list_activities(
        session,
        ctx,
        paging,
        q=q,
        activity_types=activity_type or [],
        source=source,
        owner_user_id=owner_user_id,
        company_id=company_id,
        contact_id=contact_id,
        lead_id=lead_id,
        opportunity_id=opportunity_id,
        occurred_from=occurred_from,
        occurred_to=occurred_to,
        sort=sort,
    )
    return Page(
        items=[ActivityRead.model_validate(item) for item in items],
        total=total,
        page=paging.page,
        page_size=paging.page_size,
    )


@router.get("/{activity_id}", response_model=ActivityRead, responses=ORG_SCOPED_ERRORS)
async def get_activity(activity_id: uuid.UUID, ctx: ReadCtx, session: DbSession) -> ActivityRead:
    return ActivityRead.model_validate(await service.get_activity(session, ctx, activity_id))


@router.patch("/{activity_id}", response_model=ActivityRead, responses=_WRITE_ERRORS)
async def update_activity(
    activity_id: uuid.UUID, data: ActivityUpdate, ctx: UpdateCtx, session: DbSession
) -> ActivityRead:
    return ActivityRead.model_validate(
        await service.update_activity(session, ctx, activity_id, data)
    )


@router.delete(
    "/{activity_id}", status_code=status.HTTP_204_NO_CONTENT, responses=ORG_SCOPED_ERRORS
)
async def delete_activity(activity_id: uuid.UUID, ctx: DeleteCtx, session: DbSession) -> Response:
    await service.delete_activity(session, ctx, activity_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
