# REVNEX Roadmap (≈20 weeks, 10 two-week sprints)

The customer journey REVNEX supports, end to end:

```
First Touch → Lead → Qualification → Opportunity → Customer → Onboarding → Adoption → Retention → Renewal
```

| Sprint | Weeks | Theme | Main deliverables |
|---|---|---|---|
| **1** ✅ | 1–2 | **Foundation** | FastAPI app, config, logging, errors, health/readiness, async SQLAlchemy, Alembic baseline, Redis, React shell + dashboard, Docker, tests, CI, docs |
| 2 | 3–4 | Identity & multi-tenancy | Tenants, users, memberships, roles; secure login (hashed passwords, short-lived tokens/sessions); tenant-scoped repositories + PostgreSQL RLS; Settings screen; rate limiting; security headers |
| 3 | 5–6 | Core CRM model | Companies, contacts, leads; CRUD APIs with pagination/filtering; realistic **synthetic data** generator; Companies and Leads & Contacts screens |
| 4 | 7–8 | Pipeline & activities | Opportunities, stages, activities timeline; Sales Pipeline board; dashboard metrics become live |
| 5 | 9–10 | Integrations & ingestion | Connector framework; HubSpot, Salesforce, Gmail (OAuth); billing/support/product-analytics importers; background workers on Redis; sync monitoring |
| 6 | 11–12 | Customer 360 & scoring | Unified customer timeline; identity resolution; explainable lead scoring and prioritization |
| 7 | 13–14 | AI agents | LangGraph + OpenAI research and outreach agents; structured outputs; tool allow-lists; execution tracing; **human approval** before any external action |
| 8 | 15–16 | Workflow automation | Event bus inside the monolith; trigger → condition → action workflows; audit log |
| 9 | 17–18 | Retention intelligence | Health scores, churn-risk signals, renewal pipeline and forecasting |
| 10 | 19–20 | Analytics & launch readiness | Revenue analytics and reports; performance and security hardening; observability; deployment pipeline to a chosen cloud (with owner approval) |

## Sprint 1 scope (done)

Only the technical foundation. No business features, no authentication, no AI. See the Sprint 1 report for verification status.

## Known security work scheduled for Sprint 2

These are **not implemented yet**, so do not deploy publicly or load real customer data until they are:

- Authentication and session/token management
- Authorization (roles/permissions) and tenant isolation (RLS)
- Rate limiting and brute-force protection
- HTTPS/TLS termination and HSTS (deployment concern)
- Redis password/TLS for non-local environments
- Secrets manager integration for cloud deployments
- Dependency vulnerability scanning in CI (e.g. `pip-audit`, `npm audit`, Dependabot)
