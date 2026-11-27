"""Model registry for Alembic autogenerate.

Alembic can only detect tables whose model classes have been imported. When a
business module adds models (Sprint 2+), import them here, for example:

    from app.modules.tenants import models as tenants_models  # noqa: F401

Sprint 1 intentionally defines no business tables.
"""

from app.db.base import Base

metadata = Base.metadata
