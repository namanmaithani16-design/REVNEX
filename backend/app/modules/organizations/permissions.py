"""Role-based access control (RBAC): the single place that maps roles to permissions.

Endpoints never compare role names. They ask for a *permission* (e.g.
``Permission.COMPANIES_DELETE``) and this table decides which roles have it.
Adding a role or permission later means editing this file only.

"own" vs "any": a Member may update the leads/contacts they own or created;
Managers and above may update any record in the organization.
"""

from enum import StrEnum

from app.modules.organizations.models import OrganizationRole


class Permission(StrEnum):
    ORGANIZATION_READ = "organization:read"
    ORGANIZATION_UPDATE = "organization:update"
    MEMBERS_READ = "members:read"
    MEMBERS_MANAGE = "members:manage"
    # Granting/removing the Owner role (ownership transfer) is owner-only.
    MEMBERS_MANAGE_OWNERS = "members:manage_owners"
    AUDIT_READ = "audit:read"

    COMPANIES_READ = "companies:read"
    COMPANIES_CREATE = "companies:create"
    COMPANIES_UPDATE = "companies:update"
    COMPANIES_DELETE = "companies:delete"

    CONTACTS_READ = "contacts:read"
    CONTACTS_CREATE = "contacts:create"
    CONTACTS_UPDATE_OWN = "contacts:update_own"
    CONTACTS_UPDATE_ANY = "contacts:update_any"
    CONTACTS_DELETE = "contacts:delete"

    LEADS_READ = "leads:read"
    LEADS_CREATE = "leads:create"
    LEADS_UPDATE_OWN = "leads:update_own"
    LEADS_UPDATE_ANY = "leads:update_any"
    LEADS_DELETE = "leads:delete"
    LEADS_CONVERT = "leads:convert"

    # Opportunities (Sprint 4): same own/any model as leads.
    OPPORTUNITIES_READ = "opportunities:read"
    OPPORTUNITIES_CREATE = "opportunities:create"
    OPPORTUNITIES_UPDATE_OWN = "opportunities:update_own"
    OPPORTUNITIES_UPDATE_ANY = "opportunities:update_any"
    OPPORTUNITIES_DELETE = "opportunities:delete"

    # Activities (Sprint 4B): members manage their OWN (incl. delete).
    ACTIVITIES_READ = "activities:read"
    ACTIVITIES_CREATE = "activities:create"
    ACTIVITIES_UPDATE_OWN = "activities:update_own"
    ACTIVITIES_UPDATE_ANY = "activities:update_any"
    ACTIVITIES_DELETE_OWN = "activities:delete_own"
    ACTIVITIES_DELETE_ANY = "activities:delete_any"

    # Buying signals (Sprint 4D-2). UPDATE_OWN / UPDATE_ANY authorize ONLY the
    # lifecycle actions (dismiss, resolve, reactivate); signal facts are
    # immutable. "Own" = you created the signal or own its company's account.
    SIGNALS_READ = "signals:read"
    SIGNALS_CREATE = "signals:create"
    SIGNALS_UPDATE_OWN = "signals:update_own"
    SIGNALS_UPDATE_ANY = "signals:update_any"

    # Set a record's owner to someone other than yourself.
    RECORDS_ASSIGN = "records:assign"

    # Integrations (Sprint 3): see connections and sync history / run a sync /
    # connect, disconnect and configure (this handles third-party credentials).
    INTEGRATIONS_READ = "integrations:read"
    INTEGRATIONS_SYNC = "integrations:sync"
    INTEGRATIONS_MANAGE = "integrations:manage"


_MEMBER = frozenset(
    {
        Permission.ORGANIZATION_READ,
        Permission.MEMBERS_READ,
        Permission.COMPANIES_READ,
        Permission.CONTACTS_READ,
        Permission.CONTACTS_CREATE,
        Permission.CONTACTS_UPDATE_OWN,
        Permission.LEADS_READ,
        Permission.LEADS_CREATE,
        Permission.LEADS_UPDATE_OWN,
        Permission.LEADS_CONVERT,
        Permission.OPPORTUNITIES_READ,
        Permission.OPPORTUNITIES_CREATE,
        Permission.OPPORTUNITIES_UPDATE_OWN,
        Permission.ACTIVITIES_READ,
        Permission.ACTIVITIES_CREATE,
        Permission.ACTIVITIES_UPDATE_OWN,
        Permission.ACTIVITIES_DELETE_OWN,
        Permission.SIGNALS_READ,
        Permission.SIGNALS_CREATE,
        Permission.SIGNALS_UPDATE_OWN,
        Permission.INTEGRATIONS_READ,
    }
)
_MANAGER = _MEMBER | {
    Permission.COMPANIES_CREATE,
    Permission.COMPANIES_UPDATE,
    Permission.CONTACTS_UPDATE_ANY,
    Permission.CONTACTS_DELETE,
    Permission.LEADS_UPDATE_ANY,
    Permission.LEADS_DELETE,
    Permission.OPPORTUNITIES_UPDATE_ANY,
    Permission.OPPORTUNITIES_DELETE,
    Permission.ACTIVITIES_UPDATE_ANY,
    Permission.ACTIVITIES_DELETE_ANY,
    Permission.SIGNALS_UPDATE_ANY,
    Permission.RECORDS_ASSIGN,
    Permission.INTEGRATIONS_SYNC,
}
_ADMIN = _MANAGER | {
    Permission.ORGANIZATION_UPDATE,
    Permission.MEMBERS_MANAGE,
    Permission.AUDIT_READ,
    Permission.COMPANIES_DELETE,
    Permission.INTEGRATIONS_MANAGE,
}
_OWNER = _ADMIN | {Permission.MEMBERS_MANAGE_OWNERS}

ROLE_PERMISSIONS: dict[OrganizationRole, frozenset[Permission]] = {
    OrganizationRole.OWNER: frozenset(_OWNER),
    OrganizationRole.ADMIN: frozenset(_ADMIN),
    OrganizationRole.MANAGER: frozenset(_MANAGER),
    OrganizationRole.MEMBER: _MEMBER,
}


def permissions_for(role: OrganizationRole | str) -> frozenset[Permission]:
    return ROLE_PERMISSIONS[OrganizationRole(role)]


def has_permission(role: OrganizationRole | str, permission: Permission) -> bool:
    return permission in permissions_for(role)
