"""The RBAC matrix: what each role may and may not do."""

import pytest

from app.modules.organizations.models import OrganizationRole
from app.modules.organizations.permissions import (
    ROLE_PERMISSIONS,
    Permission,
    has_permission,
    permissions_for,
)

OWNER, ADMIN, MANAGER, MEMBER = (
    OrganizationRole.OWNER,
    OrganizationRole.ADMIN,
    OrganizationRole.MANAGER,
    OrganizationRole.MEMBER,
)

# (permission, roles that MUST have it). Every other role must NOT have it.
MATRIX = [
    (Permission.ORGANIZATION_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.ORGANIZATION_UPDATE, {OWNER, ADMIN}),
    (Permission.MEMBERS_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.MEMBERS_MANAGE, {OWNER, ADMIN}),
    (Permission.MEMBERS_MANAGE_OWNERS, {OWNER}),
    (Permission.AUDIT_READ, {OWNER, ADMIN}),
    (Permission.COMPANIES_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.COMPANIES_CREATE, {OWNER, ADMIN, MANAGER}),
    (Permission.COMPANIES_UPDATE, {OWNER, ADMIN, MANAGER}),
    (Permission.COMPANIES_DELETE, {OWNER, ADMIN}),
    (Permission.CONTACTS_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.CONTACTS_CREATE, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.CONTACTS_UPDATE_OWN, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.CONTACTS_UPDATE_ANY, {OWNER, ADMIN, MANAGER}),
    (Permission.CONTACTS_DELETE, {OWNER, ADMIN, MANAGER}),
    (Permission.LEADS_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.LEADS_CREATE, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.LEADS_UPDATE_OWN, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.LEADS_UPDATE_ANY, {OWNER, ADMIN, MANAGER}),
    (Permission.LEADS_DELETE, {OWNER, ADMIN, MANAGER}),
    (Permission.LEADS_CONVERT, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.OPPORTUNITIES_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.OPPORTUNITIES_CREATE, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.OPPORTUNITIES_UPDATE_OWN, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.OPPORTUNITIES_UPDATE_ANY, {OWNER, ADMIN, MANAGER}),
    (Permission.OPPORTUNITIES_DELETE, {OWNER, ADMIN, MANAGER}),
    (Permission.ACTIVITIES_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.ACTIVITIES_CREATE, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.ACTIVITIES_UPDATE_OWN, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.ACTIVITIES_UPDATE_ANY, {OWNER, ADMIN, MANAGER}),
    (Permission.ACTIVITIES_DELETE_OWN, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.ACTIVITIES_DELETE_ANY, {OWNER, ADMIN, MANAGER}),
    (Permission.SIGNALS_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.SIGNALS_CREATE, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.SIGNALS_UPDATE_OWN, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.SIGNALS_UPDATE_ANY, {OWNER, ADMIN, MANAGER}),
    (Permission.RECORDS_ASSIGN, {OWNER, ADMIN, MANAGER}),
    (Permission.INTEGRATIONS_READ, {OWNER, ADMIN, MANAGER, MEMBER}),
    (Permission.INTEGRATIONS_SYNC, {OWNER, ADMIN, MANAGER}),
    (Permission.INTEGRATIONS_MANAGE, {OWNER, ADMIN}),
]


def test_matrix_covers_every_permission() -> None:
    assert {permission for permission, _ in MATRIX} == set(Permission)


def test_every_role_is_defined() -> None:
    assert set(ROLE_PERMISSIONS) == set(OrganizationRole)


@pytest.mark.parametrize(("permission", "allowed"), MATRIX, ids=[p.value for p, _ in MATRIX])
def test_role_permission_matrix(permission: Permission, allowed: set[OrganizationRole]) -> None:
    for role in OrganizationRole:
        assert has_permission(role, permission) is (role in allowed), (role, permission)


def test_roles_are_strictly_nested() -> None:
    # Each higher role can do everything the lower one can, and more.
    assert permissions_for(MEMBER) < permissions_for(MANAGER)
    assert permissions_for(MANAGER) < permissions_for(ADMIN)
    assert permissions_for(ADMIN) < permissions_for(OWNER)


def test_unknown_role_is_rejected() -> None:
    with pytest.raises(ValueError):
        permissions_for("super_admin")
