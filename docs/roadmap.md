# REVNEX Roadmap (≈20 weeks, 10 two-week sprints)

The customer journey REVNEX supports, end to end:

```
First Touch → Lead → Qualification → Opportunity → Customer → Onboarding → Adoption → Retention → Renewal
```

| Sprint | Weeks | Theme | Main deliverables |
|---|---|---|---|
| **1** ✅ | 1–2 | **Foundation** | FastAPI app, config, logging, errors, health/readiness, async SQLAlchemy, Alembic baseline, Redis, React shell + dashboard, Docker, tests, CI, docs |
| **2** ✅ *(awaiting owner review)* | 3–4 | **Identity, multi-tenancy & core CRM** | Users, Argon2id passwords, JWT access tokens + rotating refresh tokens with reuse detection, password reset/change; organizations, memberships, RBAC (Owner/Admin/Manager/Member); tenant isolation (scoped repositories + composite foreign keys); companies, contacts, leads with search/filters/pagination and transactional lead conversion; audit log; rate limiting; Settings, Companies, Leads & Contacts screens; live dashboard counts. *(The CRM model originally planned for Sprint 3 was delivered here.)* |
| 3 | 5–6 | *To be re-planned with the owner* | Candidates: items deferred from Sprint 2 (below), CSV import, a realistic **synthetic data generator** for demos (clearly labelled), richer search |
| 4 | 7–8 | Pipeline & activities | Opportunities, stages, activities timeline; Sales Pipeline board |
| 5 | 9–10 | Integrations & ingestion | Connector framework; HubSpot, Salesforce, Gmail (OAuth); billing/support/product-analytics importers; background workers on Redis; sync monitoring |
| 6 | 11–12 | Customer 360 & scoring | Unified customer timeline; identity resolution; explainable lead scoring and prioritization |
| 7 | 13–14 | AI agents | LangGraph + OpenAI research and outreach agents; structured outputs; tool allow-lists; execution tracing; **human approval** before any external action |
| 8 | 15–16 | Workflow automation | Event bus inside the monolith; trigger → condition → action workflows |
| 9 | 17–18 | Retention intelligence | Health scores, churn-risk signals, renewal pipeline and forecasting |
| 10 | 19–20 | Analytics & launch readiness | Revenue analytics and reports; performance and security hardening; observability; deployment pipeline to a chosen cloud (with owner approval) |

## Deferred from Sprint 2 (known gaps, not hidden)

| Item | Why deferred | Risk until done |
|---|---|---|
| Real email delivery (SMTP/SES…) | Needs a provider account (paid service; owner approval) | Password-reset emails and invitation emails cannot be sent; `dev_outbox` works in development only |
| Email verification | Needs email delivery | `is_verified` stays `false`; any address can register |
| Invitations for people without an account | Needs email delivery | Admins can only invite already-registered users |
| PostgreSQL Row-Level Security | Requires a separate non-owner DB role for the API (superusers bypass RLS) | Isolation relies on request checks, scoped repositories and composite foreign keys (all tested) |
| Platform "super admin" | Needs a controlled provisioning process | None: no such role exists |
| Searchable company picker | Simple `<select>` loads the first 100 companies | Organizations with >100 companies must use search on the Companies page |
| Expired session/token cleanup job | Needs background workers (Sprint 5) | `auth_sessions` / `refresh_tokens` rows accumulate (small) |
| Trusted-proxy configuration for client IPs | Deployment concern | Behind a proxy, IP-based rate limits count all users together (per-email limits still apply) |
| Multi-factor authentication, account lockout notifications | Scope | Password-only sign-in |

## Security work still open before any public deployment

- HTTPS/TLS termination and HSTS (deployment concern); `AUTH_COOKIE_SECURE=true` (enforced outside development)
- Redis password/TLS for non-local environments
- Secrets manager integration for cloud deployments (JWT secret, database credentials)
- Dependency vulnerability scanning in CI (`pip-audit`, `npm audit`, Dependabot)
- Row-Level Security (above)
- No compliance (SOC 2, GDPR, …) is claimed. The controls above are engineering basics, not a certification.
