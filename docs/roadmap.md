# REVNEX Roadmap (≈20 weeks, 10 two-week sprints)

The customer journey REVNEX supports, end to end:

```
First Touch → Lead → Qualification → Opportunity → Customer → Onboarding → Adoption → Retention → Renewal
```

| Sprint | Weeks | Theme | Main deliverables |
|---|---|---|---|
| **1** ✅ | 1–2 | **Foundation** | FastAPI app, config, logging, errors, health/readiness, async SQLAlchemy, Alembic baseline, Redis, React shell + dashboard, Docker, tests, CI, docs |
| **2** ✅ | 3–4 | **Identity, multi-tenancy & core CRM** | Users, Argon2id passwords, JWT access tokens + rotating refresh tokens with reuse detection, password reset/change; organizations, memberships, RBAC (Owner/Admin/Manager/Member); tenant isolation (scoped repositories + composite foreign keys); companies, contacts, leads with search/filters/pagination and transactional lead conversion; audit log; rate limiting; Settings, Companies, Leads & Contacts screens; live dashboard counts. *(The CRM model originally planned for Sprint 3 was delivered here.)* |
| **2.5** ✅ *(awaiting owner review)* | — | **Security hardening** | Restricted runtime DB role `revnex_app` (owner used only for migrations; API refuses privileged logins); PostgreSQL Row-Level Security on all organization-owned tables with transaction-local tenant context; session/token cleanup command; failed-login throttling; device/session management; Origin check on cookie endpoints; "session ended" UX; visual verification of authenticated screens |
| 3 | 5–6 | *To be re-planned with the owner* | Candidates: items deferred from Sprint 2 (below), CSV import, a realistic **synthetic data generator** for demos (clearly labelled), richer search |
| 4 | 7–8 | Pipeline & activities | Opportunities, stages, activities timeline; Sales Pipeline board |
| 5 | 9–10 | Integrations & ingestion | Connector framework; HubSpot, Salesforce, Gmail (OAuth); billing/support/product-analytics importers; background workers on Redis; sync monitoring |
| 6 | 11–12 | Customer 360 & scoring | Unified customer timeline; identity resolution; explainable lead scoring and prioritization |
| 7 | 13–14 | AI agents | LangGraph + OpenAI research and outreach agents; structured outputs; tool allow-lists; execution tracing; **human approval** before any external action |
| 8 | 15–16 | Workflow automation | Event bus inside the monolith; trigger → condition → action workflows |
| 9 | 17–18 | Retention intelligence | Health scores, churn-risk signals, renewal pipeline and forecasting |
| 10 | 19–20 | Analytics & launch readiness | Revenue analytics and reports; performance and security hardening; observability; deployment pipeline to a chosen cloud (with owner approval) |

## Deferred (known gaps, not hidden)

Done in Sprint 2.5: ~~PostgreSQL Row-Level Security~~, ~~restricted application database role~~, ~~expired session/token cleanup~~ (command; scheduling via the OS until Sprint 5 workers), ~~account throttling after failed sign-ins~~, ~~device/session management~~.

| Item | Why deferred | Risk until done |
|---|---|---|
| Real email delivery (SMTP/SES…) | Needs a provider account (paid service; owner approval) | Password-reset emails and invitation emails cannot be sent; `dev_outbox` works in development only |
| Email verification | Needs email delivery | `is_verified` stays `false`; any address can register |
| Invitations for people without an account | Needs email delivery | Admins can only invite already-registered users |
| **Multi-factor authentication (TOTP)** | Assessed in Sprint 2.5 and **not built**: it needs encrypted storage of TOTP secrets (a key-management decision), recovery codes, a two-step login (`mfa_required` → verify), step-up for sensitive actions, and email for account recovery. Doing it without those would add lock-out risk without real protection | Password-only sign-in (mitigated by Argon2id, throttling, rate limits, session revocation) |
| Security notifications (new sign-in, password changed, throttled) | Needs email delivery | Users are not told about suspicious activity |
| RLS on global identity tables (`users`, `auth_sessions`, tokens) | Sign-in must find a user before any tenant/user context exists | Protected by application logic and the restricted role only |
| Non-superuser migration owner | The local/CI Docker image's `POSTGRES_USER` is a superuser | Fine locally; in a managed cloud database use a dedicated non-superuser owner role |
| Platform "super admin" | Needs a controlled provisioning process | None: no such role exists |
| Searchable company picker | Simple `<select>` loads the first 100 companies | Organizations with >100 companies must use search on the Companies page |
| Scheduled cleanup inside the platform | Needs background workers (Sprint 5) | The cleanup command must be scheduled with the OS (cron / Task Scheduler) |
| Trusted-proxy configuration for client IPs | Deployment concern | Behind a proxy, IP-based rate limits count all users together (per-email limits and the login throttle still apply) |
| Frontend bundle splitting | Scope | One ~490 kB JS bundle (151 kB gzipped) |

## Security work still open before any public deployment

- HTTPS/TLS termination and HSTS (deployment concern); `AUTH_COOKIE_SECURE=true` (enforced outside development)
- Redis password/TLS for non-local environments
- Secrets manager integration for cloud deployments (JWT secret, database credentials)
- Dependency vulnerability scanning in CI (`pip-audit`, `npm audit`, Dependabot)
- A non-superuser migration owner in the target cloud database (RLS is already enforced for the API role)
- Schedule `python -m app.modules.identity.cleanup`
- No compliance (SOC 2, GDPR, …) is claimed. The controls above are engineering basics, not a certification.
