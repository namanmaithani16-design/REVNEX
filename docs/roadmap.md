# REVNEX Roadmap (≈20 weeks, 10 two-week sprints)

The customer journey REVNEX supports, end to end:

```
First Touch → Lead → Qualification → Opportunity → Customer → Onboarding → Adoption → Retention → Renewal
```

| Sprint | Weeks | Theme | Main deliverables |
|---|---|---|---|
| **1** ✅ | 1–2 | **Foundation** | FastAPI app, config, logging, errors, health/readiness, async SQLAlchemy, Alembic baseline, Redis, React shell + dashboard, Docker, tests, CI, docs |
| **2** ✅ | 3–4 | **Identity, multi-tenancy & core CRM** | Users, Argon2id passwords, JWT access tokens + rotating refresh tokens with reuse detection, password reset/change; organizations, memberships, RBAC (Owner/Admin/Manager/Member); tenant isolation (scoped repositories + composite foreign keys); companies, contacts, leads with search/filters/pagination and transactional lead conversion; audit log; rate limiting; Settings, Companies, Leads & Contacts screens; live dashboard counts. *(The CRM model originally planned for Sprint 3 was delivered here.)* |
| **2.5** ✅ | — | **Security hardening** | Restricted runtime DB role `revnex_app` (owner used only for migrations; API refuses privileged logins); PostgreSQL Row-Level Security on all organization-owned tables with transaction-local tenant context; session/token cleanup command; failed-login throttling; device/session management; Origin check on cookie endpoints; "session ended" UX; visual verification of authenticated screens |
| **3** ✅ | 5–6 | **Data integrations & ingestion** | Provider framework + registry; HubSpot and Salesforce connectors (OAuth, PKCE for Salesforce, paging, rate limits, token refresh); AES-256-GCM credential encryption with key versions; Redis-stream background worker with retries, back-off, crash recovery, scheduling; shared ingestion engine (validation, strong-identifier dedupe, three-way merge that keeps REVNEX edits); staged deals/opportunities; verified HubSpot webhooks; RLS on all integration tables; Data & Integrations screens. *(Pulled forward from Sprint 5; verified against mocked providers only.)* |
| **3.2** *(awaiting owner review)* | — | **Integration validation & completion** | Salesforce change notifications (Outbound Messages to a per-connection secret URL, org check, replay protection, signal-only); HubSpot OAuth on API version 2026-09; secret-safe request logging; Salesforce refresh/incremental/limit tests; CI checks forced RLS on the integration tables. *(Verified against mocked providers and synthetic messages only.)* |
| 4 *(in progress: 4A ✅, 4B ✅, 4C ✅, 4D-1 ✅, 4D-2 ✅, 4D-3 done, awaiting review)* | 7–8 | **Customer 360 & opportunity foundation** | 4A: opportunities (manual ✅; HubSpot/Salesforce deals → opportunities ✅, mocked providers only) and company account owner ✅; 4B: unified activity timeline + manual logging of calls, meetings, emails and notes ✅; 4C: explainable engagement score (engagement-v1, company level, append-only snapshots, daily refresh) ✅; 4D: per-currency revenue intelligence (4D-1 ✅: open, weighted, won, lost, by stage and company), buying signals foundation (4D-2 ✅: manual signals, lifecycle, history) and deterministic buying signals (4D-3 ✅: six signals-v1 rules, stable de-duplication, CRM creation dates); 4E: Customer 360 screens; 4F: stabilization. The Sales Pipeline (Kanban) board moved to a later sprint |
| 5 | 9–10 | More sources | Gmail/Calendar, billing (e.g. Stripe), support and product-analytics connectors on the Sprint 3 framework; live-account verification of HubSpot/Salesforce; write-back (only with explicit approval) |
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
| Scheduled auth cleanup inside the platform | The Sprint 3 worker exists; moving the cleanup command into its sweeper is a small follow-up | The cleanup command must be scheduled with the OS (cron / Task Scheduler) |
| Live HubSpot / Salesforce verification | Needs developer apps and test accounts created by the owner (free, but external accounts) | Connectors are verified against mocked APIs only; field-level surprises are possible on first real sync |
| Salesforce Change Data Capture (Pub/Sub API) | CDC needs a long-lived gRPC subscriber; Outbound Messages cover change notifications since Sprint 3.2 | Without an Outbound Message + Flow set up in Salesforce, changes arrive via scheduled incremental syncs. Outbound Messages are verified only with synthetic messages so far |
| HubSpot deal links: check with a real portal | Every sync reads them since N7-02.2, but partial answers and the required permission are not documented by HubSpot | If the permission is missing, HubSpot deal syncs fail until it is granted. A link changed on its own may only arrive with the deal's next change or a full sync |
| Re-encrypting all credentials on key rotation in one command | Needs a cross-tenant maintenance job | Credentials are re-encrypted when next used; keep old keys until then |
| Retention policy for staged external records | Scope | Staged deals stay until the connection is deleted |
| Trusted-proxy configuration for production | Handled for the Docker Compose stack in N7-01: the backend trusts `X-Forwarded-For` only from nginx's fixed address, so IP-based rate limits see the client address nginx sees. A real deployment must set its own trusted addresses, which depend on the hosting chosen | If another proxy or load balancer sits in front of nginx, IP-based rate limits count all users behind it together until it is configured as trusted (per-email limits and the login throttle still apply) |
| Frontend bundle splitting | Scope | One ~490 kB JS bundle (151 kB gzipped) |

## Security work still open before any public deployment

- HTTPS/TLS termination and HSTS (deployment concern); `AUTH_COOKIE_SECURE=true` (enforced outside development)
- Redis password/TLS for non-local environments
- Secrets manager integration for cloud deployments (JWT secret, database credentials)
- Dependency vulnerability scanning in CI (`pip-audit`, `npm audit`, Dependabot)
- A non-superuser migration owner in the target cloud database (RLS is already enforced for the API role)
- Schedule `python -m app.modules.identity.cleanup`
- No compliance (SOC 2, GDPR, …) is claimed. The controls above are engineering basics, not a certification.
