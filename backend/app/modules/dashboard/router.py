"""/api/v1/dashboard: real counts for the selected organization (no sample data)."""

from typing import Annotated

from fastapi import APIRouter, Depends
from pydantic import BaseModel
from sqlalchemy import func, select

from app.db.session import DbSession
from app.modules.companies.models import Company
from app.modules.contacts.models import Contact
from app.modules.leads.models import Lead, LeadStatus
from app.modules.organizations.dependencies import OrganizationContext, require_permission
from app.modules.organizations.models import MembershipStatus, OrganizationMembership
from app.modules.organizations.permissions import Permission
from app.schemas.common import ORG_SCOPED_ERRORS

router = APIRouter(prefix="/dashboard", tags=["dashboard"])

OPEN_LEAD_STATUSES = (LeadStatus.NEW, LeadStatus.CONTACTED, LeadStatus.QUALIFIED)


class DashboardSummary(BaseModel):
    companies_total: int
    companies_by_stage: dict[str, int]
    contacts_total: int
    leads_total: int
    leads_open: int
    leads_by_status: dict[str, int]
    active_members: int


ReadCtx = Annotated[OrganizationContext, Depends(require_permission(Permission.ORGANIZATION_READ))]


@router.get("/summary", response_model=DashboardSummary, responses=ORG_SCOPED_ERRORS)
async def summary(ctx: ReadCtx, session: DbSession) -> DashboardSummary:
    org = ctx.organization_id
    stages = dict(
        (
            await session.execute(
                select(Company.lifecycle_stage, func.count())
                .where(Company.organization_id == org)
                .group_by(Company.lifecycle_stage)
            )
        ).all()
    )
    statuses = dict(
        (
            await session.execute(
                select(Lead.status, func.count())
                .where(Lead.organization_id == org)
                .group_by(Lead.status)
            )
        ).all()
    )
    contacts = await session.scalar(
        select(func.count()).select_from(Contact).where(Contact.organization_id == org)
    )
    members = await session.scalar(
        select(func.count())
        .select_from(OrganizationMembership)
        .where(
            OrganizationMembership.organization_id == org,
            OrganizationMembership.status == MembershipStatus.ACTIVE.value,
        )
    )
    return DashboardSummary(
        companies_total=sum(stages.values()),
        companies_by_stage=stages,
        contacts_total=int(contacts or 0),
        leads_total=sum(statuses.values()),
        leads_open=sum(statuses.get(s.value, 0) for s in OPEN_LEAD_STATUSES),
        leads_by_status=statuses,
        active_members=int(members or 0),
    )
