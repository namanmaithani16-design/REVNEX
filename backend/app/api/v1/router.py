"""Aggregates every v1 endpoint router under the /api/v1 prefix."""

from fastapi import APIRouter

from app.api.v1.endpoints import dev, health
from app.core.config import Settings
from app.modules.activities.router import router as activities_router
from app.modules.companies.router import router as companies_router
from app.modules.contacts.router import router as contacts_router
from app.modules.dashboard.router import router as dashboard_router
from app.modules.engagement.router import router as engagement_router
from app.modules.identity.router import router as auth_router
from app.modules.integrations.router import router as integrations_router
from app.modules.integrations.router import webhook_router
from app.modules.intelligence.router import router as intelligence_router
from app.modules.leads.router import router as leads_router
from app.modules.opportunities.router import router as opportunities_router
from app.modules.organizations.router import router as organizations_router
from app.modules.revenue.router import router as revenue_router
from app.modules.signals.router import router as signals_router


def build_api_router(settings: Settings) -> APIRouter:
    api_router = APIRouter()
    api_router.include_router(health.router)
    api_router.include_router(auth_router)
    api_router.include_router(organizations_router)
    api_router.include_router(companies_router)
    api_router.include_router(contacts_router)
    api_router.include_router(leads_router)
    api_router.include_router(opportunities_router)
    api_router.include_router(activities_router)
    api_router.include_router(engagement_router)
    api_router.include_router(revenue_router)
    api_router.include_router(signals_router)
    api_router.include_router(intelligence_router)
    api_router.include_router(dashboard_router)
    api_router.include_router(integrations_router)
    api_router.include_router(webhook_router)
    # Development-only: config validation forbids dev_outbox outside dev/test.
    if settings.email_backend == "dev_outbox":
        api_router.include_router(dev.router)
    return api_router
