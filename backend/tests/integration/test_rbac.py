"""Role-based access control, verified through the real API.

One organization with an Owner, an Admin, a Manager and a Member. Each test
checks who may and who may not perform an operation.
"""

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import pytest

from tests.integration.conftest import Actor


@dataclass
class Team:
    owner: Actor
    admin: Actor
    manager: Actor
    member: Actor
    memberships: dict[str, str]

    @property
    def org(self) -> str:
        assert self.owner.organization_id
        return self.owner.organization_id

    def by_role(self, role: str) -> Actor:
        actor: Actor = getattr(self, role)
        return actor


@pytest.fixture
async def team(register: Callable[..., Any], add_member: Callable[..., Any]) -> Team:
    owner: Actor = await register("owner", organization_name="Team Org")
    actors = {"owner": owner}
    memberships: dict[str, str] = {}
    for role in ("admin", "manager", "member"):
        actor: Actor = await register(role)
        memberships[role] = await add_member(owner, actor, role)
        actor.organization_id = owner.organization_id  # act inside the team org
        actors[role] = actor
    return Team(memberships=memberships, **actors)


ROLES = ("owner", "admin", "manager", "member")


async def _create_company(actor: Actor, name: str) -> Any:
    return await actor.post("/api/v1/companies", json={"name": name})


@pytest.mark.parametrize(
    ("role", "allowed"), [("owner", True), ("admin", True), ("manager", True), ("member", False)]
)
async def test_company_create_and_update(team: Team, role: str, allowed: bool) -> None:
    actor = team.by_role(role)
    created = await _create_company(actor, f"{role} co")
    assert created.status_code == (201 if allowed else 403)
    existing = await _create_company(team.owner, f"for {role}")
    updated = await actor.patch(
        f"/api/v1/companies/{existing.json()['id']}", json={"industry": "X"}
    )
    assert updated.status_code == (200 if allowed else 403)
    if not allowed:
        assert created.json()["error"]["code"] == "permission_denied"
        assert created.json()["error"]["details"]["required_permission"] == "companies:create"


@pytest.mark.parametrize(
    ("role", "allowed"), [("owner", True), ("admin", True), ("manager", False), ("member", False)]
)
async def test_company_delete(team: Team, role: str, allowed: bool) -> None:
    company = await _create_company(team.owner, f"to delete by {role}")
    response = await team.by_role(role).delete(f"/api/v1/companies/{company.json()['id']}")
    assert response.status_code == (204 if allowed else 403)


@pytest.mark.parametrize("role", ROLES)
async def test_everyone_can_read_companies_and_create_leads_and_contacts(
    team: Team, role: str
) -> None:
    actor = team.by_role(role)
    assert (await actor.get("/api/v1/companies")).status_code == 200
    lead = await actor.post(
        "/api/v1/leads", json={"first_name": "A", "last_name": role, "source": "event"}
    )
    assert lead.status_code == 201
    assert lead.json()["owner_user_id"] == actor.user_id  # defaults to the creator
    contact = await actor.post("/api/v1/contacts", json={"first_name": "C", "last_name": role})
    assert contact.status_code == 201


async def test_member_edits_only_own_leads_and_contacts(team: Team) -> None:
    owners_lead = await team.owner.post(
        "/api/v1/leads", json={"first_name": "Owned", "last_name": "ByOwner", "source": "website"}
    )
    members_lead = await team.member.post(
        "/api/v1/leads", json={"first_name": "Owned", "last_name": "ByMember", "source": "website"}
    )
    other = await team.member.patch(
        f"/api/v1/leads/{owners_lead.json()['id']}", json={"status": "contacted"}
    )
    assert other.status_code == 403
    assert other.json()["error"]["code"] == "not_record_owner"
    own = await team.member.patch(
        f"/api/v1/leads/{members_lead.json()['id']}", json={"status": "contacted"}
    )
    assert own.status_code == 200
    # Managers may edit anyone's.
    manager = await team.manager.patch(
        f"/api/v1/leads/{owners_lead.json()['id']}", json={"status": "qualified"}
    )
    assert manager.status_code == 200

    owners_contact = await team.owner.post(
        "/api/v1/contacts", json={"first_name": "Owned", "last_name": "Contact"}
    )
    denied = await team.member.patch(
        f"/api/v1/contacts/{owners_contact.json()['id']}", json={"job_title": "CEO"}
    )
    assert denied.status_code == 403


async def test_member_cannot_convert_someone_elses_lead_or_create_companies_by_conversion(
    team: Team,
) -> None:
    owners_lead = await team.owner.post(
        "/api/v1/leads", json={"first_name": "A", "last_name": "B", "source": "website"}
    )
    denied = await team.member.post(f"/api/v1/leads/{owners_lead.json()['id']}/convert", json={})
    assert denied.status_code == 403
    own_lead = await team.member.post(
        "/api/v1/leads", json={"first_name": "C", "last_name": "D", "source": "website"}
    )
    with_company = await team.member.post(
        f"/api/v1/leads/{own_lead.json()['id']}/convert", json={"create_company": {"name": "New"}}
    )
    assert with_company.status_code == 403
    plain = await team.member.post(f"/api/v1/leads/{own_lead.json()['id']}/convert", json={})
    assert plain.status_code == 200


async def test_member_cannot_assign_records_to_others(team: Team) -> None:
    to_other = await team.member.post(
        "/api/v1/leads",
        json={
            "first_name": "A",
            "last_name": "B",
            "source": "other",
            "owner_user_id": team.owner.user_id,
        },
    )
    assert to_other.status_code == 403
    to_self = await team.member.post(
        "/api/v1/leads",
        json={
            "first_name": "A",
            "last_name": "B",
            "source": "other",
            "owner_user_id": team.member.user_id,
        },
    )
    assert to_self.status_code == 201
    by_manager = await team.manager.post(
        "/api/v1/leads",
        json={
            "first_name": "A",
            "last_name": "B",
            "source": "other",
            "owner_user_id": team.member.user_id,
        },
    )
    assert by_manager.status_code == 201


@pytest.mark.parametrize(
    ("role", "allowed"), [("owner", True), ("admin", True), ("manager", True), ("member", False)]
)
async def test_lead_and_contact_delete(team: Team, role: str, allowed: bool) -> None:
    actor = team.by_role(role)
    lead = await actor.post(
        "/api/v1/leads", json={"first_name": "A", "last_name": "B", "source": "other"}
    )
    contact = await actor.post("/api/v1/contacts", json={"first_name": "A", "last_name": "B"})
    expected = 204 if allowed else 403
    assert (await actor.delete(f"/api/v1/leads/{lead.json()['id']}")).status_code == expected
    assert (await actor.delete(f"/api/v1/contacts/{contact.json()['id']}")).status_code == expected


@pytest.mark.parametrize(
    ("role", "allowed"), [("owner", True), ("admin", True), ("manager", False), ("member", False)]
)
async def test_organization_settings_update(team: Team, role: str, allowed: bool) -> None:
    response = await team.by_role(role).patch(
        f"/api/v1/organizations/{team.org}", json={"description": f"edited by {role}"}
    )
    assert response.status_code == (200 if allowed else 403)


@pytest.mark.parametrize("role", ("manager", "member"))
async def test_lower_roles_cannot_escalate_themselves_or_others(team: Team, role: str) -> None:
    actor = team.by_role(role)
    for target in ("admin", "manager", "member"):
        response = await actor.patch(
            f"/api/v1/organizations/{team.org}/members/{team.memberships[target]}",
            json={"role": "owner"},
        )
        assert response.status_code == 403, (role, target)
    # Role is unchanged in the database.
    members = (await team.owner.get(f"/api/v1/organizations/{team.org}/members")).json()
    roles = {m["email"].split("@")[0]: m["role"] for m in members}
    assert roles == {"owner": "owner", "admin": "admin", "manager": "manager", "member": "member"}


async def test_admin_cannot_make_themselves_owner(team: Team) -> None:
    response = await team.admin.patch(
        f"/api/v1/organizations/{team.org}/members/{team.memberships['admin']}",
        json={"role": "owner"},
    )
    assert response.status_code == 403


async def test_role_cannot_be_forged_by_the_client(team: Team) -> None:
    """Extra fields like 'role' in a request body or a forged header are ignored:
    authorization always comes from the membership stored in the database."""
    response = await team.member.client.post(
        "/api/v1/companies",
        json={"name": "Forged", "role": "owner", "organization_id": team.org},
        headers={**team.member.headers(), "X-Role": "owner"},
    )
    assert response.status_code == 403


async def test_invalid_role_value_rejected(team: Team) -> None:
    response = await team.owner.patch(
        f"/api/v1/organizations/{team.org}/members/{team.memberships['member']}",
        json={"role": "super_admin"},
    )
    assert response.status_code == 422


async def test_unauthenticated_requests_get_401_not_403(team: Team) -> None:
    anonymous = team.owner.client
    for method, url in (
        ("GET", "/api/v1/companies"),
        ("POST", "/api/v1/leads"),
        ("GET", f"/api/v1/organizations/{team.org}"),
    ):
        response = await anonymous.request(method, url, headers={"X-Organization-ID": team.org})
        assert response.status_code == 401, url


async def test_missing_organization_header_is_a_clear_400(team: Team) -> None:
    response = await team.owner.client.get(
        "/api/v1/companies", headers={"Authorization": f"Bearer {team.owner.access_token}"}
    )
    assert response.status_code == 400
    assert response.json()["error"]["code"] == "organization_required"
    bad = await team.owner.client.get(
        "/api/v1/companies",
        headers={"Authorization": f"Bearer {team.owner.access_token}", "X-Organization-ID": "abc"},
    )
    assert bad.status_code == 400
