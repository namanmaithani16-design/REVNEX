"""Model registry for Alembic autogenerate.

Alembic can only detect tables whose model classes have been imported. When a
business module adds models, import its ``models`` module here.
"""

from app.db.base import Base
from app.modules.activities import models as activities_models  # noqa: F401
from app.modules.audit import models as audit_models  # noqa: F401
from app.modules.companies import models as companies_models  # noqa: F401
from app.modules.contacts import models as contacts_models  # noqa: F401
from app.modules.engagement import models as engagement_models  # noqa: F401
from app.modules.identity import models as identity_models  # noqa: F401
from app.modules.integrations import models as integrations_models  # noqa: F401
from app.modules.intelligence import models as intelligence_models  # noqa: F401
from app.modules.leads import models as leads_models  # noqa: F401
from app.modules.opportunities import models as opportunities_models  # noqa: F401
from app.modules.organizations import models as organizations_models  # noqa: F401
from app.modules.signals import models as signals_models  # noqa: F401

metadata = Base.metadata
