"""Organizations, memberships, invitations and owner protection."""

from collections.abc import Callable
from typing import Any

from sqlalchemy import select

from app.db.session import Database
from app.modules.audit.models import AuditEvent
from tests.integration.conftest import Actor

Register = Callable[..., Any]
AddMember = Callable[..., Any]


async def _members(actor: Actor) -> dict[str, dict[str, Any]]:
    response = await actor.get(f"/api/v1/organizations/{actor.organization_id}/members")
    assert response.status_code == 200, response.text
    return {m["email"]: m for m in response.json()}


async def test_create_and_list_organizations(register: Register) -> None:
    ada: Actor = await register("ada", organization_name="First Org")
    created = await ada.post(
        "/api/v1/organizations",
        json={"name": "Second Org", "website": "https://second.example", "country": "in"},
    )
    assert created.status_code == 201
    body = created.json()
    assert body["role"] == "owner" and body["status"] == "active"
    assert body["organization"]["slug"] == "second-org"
    assert body["organization"]["country"] == "IN"

    listed = await ada.get("/api/v1/organizations")
    assert [o["organization"]["name"] for o in listed.json()] == ["First Org", "Second Org"]


async def test_slug_collision_gets_a_suffix_and_explicit_slug_conflicts(register: Register) -> None:
    ada: Actor = await register("ada", organization_name="Acme")
    second = await ada.post("/api/v1/organizations", json={"name": "Acme"})
    assert second.status_code == 201
    assert second.json()["organization"]["slug"].startswith("acme-")
    taken = await ada.post("/api/v1/organizations", json={"name": "Other", "slug": "acme"})
    assert taken.status_code == 409
    assert taken.json()["error"]["code"] == "slug_taken"


async def test_organization_update_by_owner(register: Register, database: Database) -> None:
    ada: Actor = await register("ada")
    response = await ada.patch(
        f"/api/v1/organizations/{ada.organization_id}",
        json={"name": "Renamed", "timezone": "Asia/Kolkata", "industry": "SaaS"},
    )
    assert response.status_code == 200
    assert response.json()["name"] == "Renamed"
    assert response.json()["timezone"] == "Asia/Kolkata"
    bad = await ada.patch(f"/api/v1/organizations/{ada.organization_id}", json={"name": None})
    assert bad.status_code == 422
    async with database.session_factory() as session:
        event = await session.scalar(
            select(AuditEvent).where(AuditEvent.event_type == "organization.updated")
        )
        assert event is not None
        assert event.event_metadata["changed_fields"] == ["industry", "name", "timezone"]


async def test_invite_and_accept_membership(register: Register, database: Database) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    org = ada.organization_id

    invited = await ada.post(
        f"/api/v1/organizations/{org}/members", json={"email": "BOB@example.com", "role": "manager"}
    )
    assert invited.status_code == 201
    assert invited.json()["status"] == "invited"

    # Invited is not active: bob cannot use the organization yet.
    blocked = await bob.get(f"/api/v1/organizations/{org}")
    assert blocked.status_code == 403
    assert blocked.json()["error"]["code"] == "membership_inactive"
    # But he sees the pending invitation.
    pending = [
        o for o in (await bob.get("/api/v1/organizations")).json() if o["status"] == "invited"
    ]
    assert [o["organization"]["id"] for o in pending] == [org]

    accepted = await bob.post(f"/api/v1/organizations/{org}/invitation/accept")
    assert accepted.status_code == 200
    assert accepted.json()["role"] == "manager" and accepted.json()["status"] == "active"
    assert (await bob.get(f"/api/v1/organizations/{org}")).status_code == 200

    members = await _members(ada)
    assert members["bob@example.com"]["role"] == "manager"
    assert members["bob@example.com"]["joined_at"] is not None


async def test_invite_errors(register: Register, add_member: AddMember) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    org = ada.organization_id
    unknown = await ada.post(
        f"/api/v1/organizations/{org}/members", json={"email": "ghost@example.com"}
    )
    assert unknown.status_code == 404
    assert unknown.json()["error"]["code"] == "user_not_registered"
    await add_member(ada, bob, "member")
    again = await ada.post(f"/api/v1/organizations/{org}/members", json={"email": bob.email})
    assert again.status_code == 409
    # Only the invitee can accept; there is nothing to accept for bob now.
    assert (await bob.post(f"/api/v1/organizations/{org}/invitation/accept")).status_code == 404


async def test_admin_cannot_accept_on_behalf_of_invitee(register: Register) -> None:
    ada: Actor = await register("ada")
    await register("bob")
    org = ada.organization_id
    invited = await ada.post(
        f"/api/v1/organizations/{org}/members", json={"email": "bob@example.com"}
    )
    forced = await ada.patch(
        f"/api/v1/organizations/{org}/members/{invited.json()['membership_id']}",
        json={"status": "active"},
    )
    assert forced.status_code == 409
    assert forced.json()["error"]["code"] == "invitation_pending"


async def test_suspended_member_is_rejected_everywhere(
    register: Register, add_member: AddMember
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    membership_id = await add_member(ada, bob, "manager")
    org = ada.organization_id

    suspended = await ada.patch(
        f"/api/v1/organizations/{org}/members/{membership_id}", json={"status": "suspended"}
    )
    assert suspended.status_code == 200

    for url in (f"/api/v1/organizations/{org}", "/api/v1/companies", "/api/v1/leads"):
        response = await bob.get(url, org=org)
        assert response.status_code == 403, url
        assert response.json()["error"]["code"] == "membership_inactive"

    reactivated = await ada.patch(
        f"/api/v1/organizations/{org}/members/{membership_id}", json={"status": "active"}
    )
    assert reactivated.status_code == 200
    assert (await bob.get("/api/v1/companies", org=org)).status_code == 200


async def test_role_change_is_audited(
    register: Register, add_member: AddMember, database: Database
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    membership_id = await add_member(ada, bob, "member")
    response = await ada.patch(
        f"/api/v1/organizations/{ada.organization_id}/members/{membership_id}",
        json={"role": "admin"},
    )
    assert response.status_code == 200 and response.json()["role"] == "admin"
    async with database.session_factory() as session:
        event = await session.scalar(
            select(AuditEvent).where(AuditEvent.event_type == "membership.role_changed")
        )
        assert event is not None
        assert event.event_metadata["role"] == {"from": "member", "to": "admin"}


# --- owner protection ----------------------------------------------------------


async def test_nobody_can_change_their_own_role(register: Register, add_member: AddMember) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    bob_membership = await add_member(ada, bob, "admin")
    org = ada.organization_id
    own = await bob.patch(
        f"/api/v1/organizations/{org}/members/{bob_membership}", json={"role": "owner"}
    )
    assert own.status_code == 403
    assert own.json()["error"]["code"] == "self_modification"
    members = await _members(ada)
    ada_membership = members["ada@example.com"]["membership_id"]
    owner_self = await ada.patch(
        f"/api/v1/organizations/{org}/members/{ada_membership}", json={"role": "member"}
    )
    assert owner_self.status_code == 403


async def test_admin_cannot_grant_or_touch_owner_role(
    register: Register, add_member: AddMember
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    carol: Actor = await register("carol")
    await add_member(ada, bob, "admin")
    carol_membership = await add_member(ada, carol, "member")
    org = ada.organization_id
    ada_membership = (await _members(ada))["ada@example.com"]["membership_id"]

    promote = await bob.patch(
        f"/api/v1/organizations/{org}/members/{carol_membership}", json={"role": "owner"}
    )
    assert promote.status_code == 403
    demote_owner = await bob.patch(
        f"/api/v1/organizations/{org}/members/{ada_membership}", json={"role": "member"}
    )
    assert demote_owner.status_code == 403
    suspend_owner = await bob.patch(
        f"/api/v1/organizations/{org}/members/{ada_membership}", json={"status": "suspended"}
    )
    assert suspend_owner.status_code == 403
    remove_owner = await bob.delete(f"/api/v1/organizations/{org}/members/{ada_membership}")
    assert remove_owner.status_code == 403
    invite_owner = await bob.post(
        f"/api/v1/organizations/{org}/members", json={"email": "dave@example.com", "role": "owner"}
    )
    assert invite_owner.status_code == 403
    # Admin CAN manage non-owners.
    ok = await bob.patch(
        f"/api/v1/organizations/{org}/members/{carol_membership}", json={"role": "manager"}
    )
    assert ok.status_code == 200
    assert (await _members(ada))["ada@example.com"]["role"] == "owner"


async def test_ownership_transfer_and_last_owner_protection(
    register: Register, add_member: AddMember
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    bob_membership = await add_member(ada, bob, "admin")
    org = ada.organization_id
    ada_membership = (await _members(ada))["ada@example.com"]["membership_id"]

    # The only owner cannot leave.
    leave = await ada.delete(f"/api/v1/organizations/{org}/members/{ada_membership}")
    assert leave.status_code == 409
    assert leave.json()["error"]["code"] == "last_owner"

    # Owner promotes bob to owner (transfer), then bob demotes ada.
    promote = await ada.patch(
        f"/api/v1/organizations/{org}/members/{bob_membership}", json={"role": "owner"}
    )
    assert promote.status_code == 200
    demote = await bob.patch(
        f"/api/v1/organizations/{org}/members/{ada_membership}", json={"role": "admin"}
    )
    assert demote.status_code == 200

    # Now bob is the only owner: ada (admin) cannot remove or demote him.
    assert (
        await ada.delete(f"/api/v1/organizations/{org}/members/{bob_membership}")
    ).status_code == 403
    # ...and bob cannot leave while he is the last owner.
    assert (
        await bob.delete(f"/api/v1/organizations/{org}/members/{bob_membership}")
    ).status_code == 409


async def test_member_can_leave_and_owned_records_become_unassigned(
    register: Register, add_member: AddMember
) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    bob_membership = await add_member(ada, bob, "member")
    org = ada.organization_id
    lead = await bob.post(
        "/api/v1/leads", org=org, json={"first_name": "L", "last_name": "One", "source": "website"}
    )
    assert lead.status_code == 201
    assert lead.json()["organization_id"] == org
    assert lead.json()["owner_user_id"] == bob.user_id

    left = await bob.delete(f"/api/v1/organizations/{org}/members/{bob_membership}")
    assert left.status_code == 204
    after = await ada.get(f"/api/v1/leads/{lead.json()['id']}")
    assert after.status_code == 200
    assert after.json()["owner_user_id"] is None
    assert (await bob.get("/api/v1/leads", org=org)).status_code == 404  # no longer a member


async def test_member_cannot_manage_members(register: Register, add_member: AddMember) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    await register("carol")
    await add_member(ada, bob, "manager")
    org = ada.organization_id
    ada_membership = (await _members(ada))["ada@example.com"]["membership_id"]
    invite = await bob.post(
        f"/api/v1/organizations/{org}/members", json={"email": "carol@example.com"}
    )
    assert invite.status_code == 403
    assert invite.json()["error"]["details"]["required_permission"] == "members:manage"
    remove = await bob.delete(f"/api/v1/organizations/{org}/members/{ada_membership}")
    assert remove.status_code == 403
    # Every member can still see the member list.
    assert (await bob.get(f"/api/v1/organizations/{org}/members")).status_code == 200


async def test_audit_log_visible_to_admins_only(register: Register, add_member: AddMember) -> None:
    ada: Actor = await register("ada")
    bob: Actor = await register("bob")
    await add_member(ada, bob, "manager")
    org = ada.organization_id
    events = await ada.get(f"/api/v1/organizations/{org}/audit-events")
    assert events.status_code == 200
    types = [e["event_type"] for e in events.json()["items"]]
    assert "organization.created" in types and "membership.invited" in types
    assert (await bob.get(f"/api/v1/organizations/{org}/audit-events")).status_code == 403
