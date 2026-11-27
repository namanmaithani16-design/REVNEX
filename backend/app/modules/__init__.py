"""Business modules of the REVNEX modular monolith.

Each module is a self-contained package that owns one business capability and
follows the same internal layout:

    modules/<name>/
        router.py        HTTP endpoints (thin: parse input, call service)
        service.py       business rules (no HTTP, no SQL details)
        repository.py    database access (SQLAlchemy queries)
        models.py        SQLAlchemy tables (always tenant-scoped)
        schemas.py       Pydantic request/response contracts

Modules talk to each other through services, never through each other's
tables. Planned modules (none are implemented in Sprint 1):

    tenants, auth, companies, contacts, pipeline, customer360, integrations,
    ingestion, intelligence, agents, workflows, risk, renewals, analytics

See docs/architecture.md for the full plan.
"""
