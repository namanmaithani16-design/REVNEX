"""Unit tests for the integration framework (no database; providers are MOCKED)."""

import base64
import hashlib
import json
from collections.abc import AsyncIterator
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest

from app.core.config import Settings
from app.core.middleware import loggable_path
from app.modules.integrations.crypto import (
    CredentialCipher,
    DecryptionError,
    DisabledCipher,
    EncryptionNotConfiguredError,
    build_cipher,
    generate_key,
    parse_keys,
)
from app.modules.integrations.ingestion import _date, _decimal, _outcome
from app.modules.integrations.jobs import backoff_seconds
from app.modules.integrations.models import SyncObjectType
from app.modules.integrations.providers.base import (
    ConnectionAccess,
    ProviderError,
    ProviderErrorCode,
    RecordPage,
)
from app.modules.integrations.providers.hubspot import HubSpotProvider, _parse_links
from app.modules.integrations.providers.salesforce import SalesforceProvider
from app.modules.integrations.webhooks import (
    MAX_SALESFORCE_NOTIFICATIONS,
    SALESFORCE_ACK,
    WebhookRejectedError,
    hubspot_signature,
    parse_hubspot_events,
    parse_salesforce_outbound,
    same_salesforce_id,
    verify_hubspot_request,
)
from tests.conftest import TEST_JWT_SECRET, make_settings
from tests.fake_crm import (
    SF_INSTANCE,
    Failure,
    FakeCRM,
    salesforce_outbound_message,
    sf_stamp,
)

KEY_1 = generate_key()
KEY_2 = generate_key()


def integration_settings(**overrides: object) -> Settings:
    values: dict[str, object] = {
        "hubspot_client_id": "hs-client",
        "hubspot_client_secret": "hs-secret",
        "salesforce_client_id": "sf-client",
        "salesforce_client_secret": "sf-secret",
        "integration_encryption_keys": f"v1:{KEY_1}",
    }
    values.update(overrides)
    return make_settings(**values)


@pytest.fixture
def crm() -> FakeCRM:
    return FakeCRM()


@pytest.fixture
async def http(crm: FakeCRM) -> AsyncIterator[httpx.AsyncClient]:
    client = crm.client()
    yield client
    await client.aclose()


# --- crypto ------------------------------------------------------------------------------


def test_encryption_round_trip_and_aad_binding() -> None:
    cipher = CredentialCipher(parse_keys(f"v1:{KEY_1}"), "v1")
    sealed = cipher.encrypt("secret-token", aad="credential:A:access_token")
    assert b"secret-token" not in sealed.ciphertext
    assert sealed.key_version == "v1"
    assert cipher.decrypt(sealed.ciphertext, key_version="v1", aad="credential:A:access_token") == (
        "secret-token"
    )
    # Moved to another connection or field: refuses to decrypt.
    with pytest.raises(DecryptionError):
        cipher.decrypt(sealed.ciphertext, key_version="v1", aad="credential:B:access_token")
    # Tampered ciphertext: refuses.
    tampered = sealed.ciphertext[:-1] + bytes([sealed.ciphertext[-1] ^ 1])
    with pytest.raises(DecryptionError):
        cipher.decrypt(tampered, key_version="v1", aad="credential:A:access_token")
    # Same plaintext twice -> different ciphertext (random nonce).
    assert (
        cipher.encrypt("secret-token", aad="x").ciphertext
        != cipher.encrypt("secret-token", aad="x").ciphertext
    )


def test_key_rotation_keeps_old_ciphertext_readable() -> None:
    old = CredentialCipher(parse_keys(f"v1:{KEY_1}"), "v1")
    sealed = old.encrypt("token", aad="a")
    rotated = CredentialCipher(parse_keys(f"v1:{KEY_1},v2:{KEY_2}"), "v2")
    assert rotated.decrypt(sealed.ciphertext, key_version="v1", aad="a") == "token"
    assert rotated.needs_reencryption("v1")
    assert rotated.encrypt("token", aad="a").key_version == "v2"
    removed = CredentialCipher(parse_keys(f"v2:{KEY_2}"), "v2")
    with pytest.raises(DecryptionError):
        removed.decrypt(sealed.ciphertext, key_version="v1", aad="a")


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ("v1:c2hvcnQ", "32 bytes"),  # valid base64url, only 5 bytes
        ("v1:%%%", "base64url"),
        ("nocolon", "look like"),
        (f"v1:{KEY_1},v1:{KEY_2}", "twice"),
        ("", "No encryption keys"),
    ],
)
def test_bad_keys_are_rejected(raw: str, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        parse_keys(raw)


def test_no_keys_means_no_storage_never_plaintext() -> None:
    cipher = build_cipher(None, None)
    assert isinstance(cipher, DisabledCipher)
    with pytest.raises(EncryptionNotConfiguredError):
        cipher.encrypt("token", aad="a")


def test_config_rejects_unsafe_integration_settings() -> None:
    # Reusing the JWT signing secret as an encryption key is refused.
    with pytest.raises(ValueError, match=r"32 bytes|JWT"):
        make_settings(integration_encryption_keys=f"v1:{TEST_JWT_SECRET}")
    with pytest.raises(ValueError, match="ACTIVE_KEY"):
        make_settings(
            integration_encryption_keys=f"v1:{KEY_1}", integration_encryption_active_key="v9"
        )
    with pytest.raises(ValueError, match="https"):
        make_settings(
            environment="staging",
            jwt_secret_key="x" * 40,
            auth_cookie_secure=True,
            email_backend="disabled",
            password_hash_time_cost=3,
            password_hash_memory_kib=65536,
            integration_oauth_redirect_url="http://app.example.com/integrations/oauth/callback",
            hubspot_client_id="hs-client",
        )
    with pytest.raises(ValueError, match="SALESFORCE_LOGIN_URL"):
        make_settings(salesforce_login_url="https://evil.example.com")
    production_like = {
        "environment": "staging",
        "jwt_secret_key": "x" * 40,
        "auth_cookie_secure": True,
        "email_backend": "disabled",
        "password_hash_time_cost": 3,
        "password_hash_memory_kib": 65536,
    }
    with pytest.raises(ValueError, match="SALESFORCE_WEBHOOK_BASE_URL must use https"):
        make_settings(
            **production_like,
            salesforce_webhook_base_url="http://api.example.com/api/v1/webhooks/salesforce",
        )
    with pytest.raises(ValueError, match="query or fragment"):
        make_settings(
            salesforce_webhook_base_url="https://api.example.com/api/v1/webhooks/salesforce?x=1"
        )
    settings = integration_settings()
    assert str(settings.oauth_redirect_url) == "http://localhost:5173/integrations/oauth/callback"


# --- HubSpot (mocked) -----------------------------------------------------------------------


async def test_hubspot_authorization_url(http: httpx.AsyncClient) -> None:
    provider = HubSpotProvider(http, integration_settings())
    url = provider.authorization_url(
        state="s" * 43, redirect_uri="http://localhost:5173/cb", code_challenge=None
    )
    parts = urlsplit(url)
    query = parse_qs(parts.query)
    assert (
        f"{parts.scheme}://{parts.netloc}{parts.path}" == "https://app.hubspot.com/oauth/authorize"
    )
    assert query["client_id"] == ["hs-client"]
    assert query["state"] == ["s" * 43]
    assert "crm.objects.contacts.read" in query["scope"][0].split(" ")
    assert "hs-secret" not in url


async def test_hubspot_not_configured(http: httpx.AsyncClient) -> None:
    provider = HubSpotProvider(http, make_settings())
    assert not provider.is_configured()
    with pytest.raises(ProviderError) as caught:
        provider.authorization_url(state="x", redirect_uri="y", code_challenge=None)
    assert caught.value.code is ProviderErrorCode.NOT_CONFIGURED


async def test_hubspot_token_exchange_refresh_and_account(
    crm: FakeCRM, http: httpx.AsyncClient
) -> None:
    provider = HubSpotProvider(http, integration_settings())
    tokens = await provider.exchange_code(
        code="good-code", redirect_uri="http://cb", code_verifier=None
    )
    assert tokens.access_token == "hs-access-1"
    assert tokens.refresh_token == "hs-refresh-1"
    assert tokens.expires_at is not None and tokens.expires_at > datetime.now(UTC)
    assert "hs-access" not in repr(tokens)  # tokens never appear in logs/reprs
    form = crm.hubspot.token_requests[0]
    assert form["grant_type"] == "authorization_code" and form["redirect_uri"] == "http://cb"

    account = await provider.fetch_account(ConnectionAccess(tokens.access_token, {}))
    assert account.external_account_id == "12345"
    assert account.name == "acme.hubspot.com"

    refreshed = await provider.refresh("hs-refresh-1", {})
    assert refreshed.access_token == "hs-access-2"
    assert refreshed.refresh_token == "hs-refresh-1"

    # A used / bad code and a revoked refresh token both mean "reconnect".
    with pytest.raises(ProviderError) as bad_code:
        await provider.exchange_code(code="good-code", redirect_uri="http://cb", code_verifier=None)
    assert bad_code.value.code is ProviderErrorCode.AUTH_REVOKED
    crm.hubspot.refresh_revoked = True
    with pytest.raises(ProviderError) as revoked:
        await provider.refresh("hs-refresh-1", {})
    assert revoked.value.code is ProviderErrorCode.AUTH_REVOKED
    assert not revoked.value.retryable


async def test_hubspot_full_sync_paging_and_normalization(
    crm: FakeCRM, http: httpx.AsyncClient
) -> None:
    now = datetime.now(UTC)
    for i in range(5):
        crm.hubspot.put(
            "companies",
            str(100 + i),
            now,
            name=f"Co {i}",
            domain=f"co{i}.com",
            industry="COMPUTER_SOFTWARE",
            numberofemployees="42",
        )
    crm.hubspot.access_tokens.add("tok")
    provider = HubSpotProvider(http, integration_settings())
    access = ConnectionAccess("tok", {})
    first = await provider.fetch_page(
        access, SyncObjectType.COMPANY, since=None, page_token=None, page_size=2
    )
    assert [r.external_id for r in first.records] == ["100", "101"]
    assert first.records[0].fields["industry"] == "Computer Software"
    assert first.records[0].fields["employee_count"] == 42
    assert first.next_page_token == "2"
    seen = [r.external_id for r in first.records]
    token = first.next_page_token
    while token:
        page = await provider.fetch_page(
            access, SyncObjectType.COMPANY, since=None, page_token=token, page_size=2
        )
        seen += [r.external_id for r in page.records]
        token = page.next_page_token
    assert seen == ["100", "101", "102", "103", "104"]


async def test_hubspot_incremental_search_and_result_cap(
    crm: FakeCRM, http: httpx.AsyncClient
) -> None:
    old, new = datetime.now(UTC) - timedelta(days=3), datetime.now(UTC)
    crm.hubspot.put("contacts", "1", old, firstname="Old", lastname="One")
    crm.hubspot.put(
        "contacts", "2", new, firstname="New", lastname="Two", associatedcompanyid="100"
    )
    crm.hubspot.access_tokens.add("tok")
    provider = HubSpotProvider(http, integration_settings())
    page = await provider.fetch_page(
        ConnectionAccess("tok", {}),
        SyncObjectType.CONTACT,
        since=new - timedelta(seconds=1),
        page_token=None,
        page_size=50,
    )
    assert [r.external_id for r in page.records] == ["2"]
    assert page.records[0].fields["company_external_id"] == "100"
    assert ("POST", "/crm/v3/objects/contacts/search") in crm.hubspot.calls
    # Near the 10,000-result cap the provider asks the engine to restart from the cursor.
    for i in range(3):
        crm.hubspot.put("contacts", f"x{i}", new, firstname="A", lastname="B")
    capped = await provider.fetch_page(
        ConnectionAccess("tok", {}),
        SyncObjectType.CONTACT,
        since=new - timedelta(seconds=1),
        page_token="9950",
        page_size=200,
    )
    assert capped.next_page_token is None


async def test_hubspot_search_pages_with_an_integer_after(
    crm: FakeCRM, http: httpx.AsyncClient
) -> None:
    # The fake rejects a string `after` (HubSpot's search guide: "format the
    # value in the after parameter as an integer").
    now = datetime.now(UTC)
    for i in range(5):
        when = now + timedelta(seconds=i)
        crm.hubspot.put("contacts", f"c{i}", when, firstname="A", lastname="B")
    crm.hubspot.access_tokens.add("tok")
    provider = HubSpotProvider(http, integration_settings())
    seen: list[str] = []
    token: str | None = None
    for _ in range(10):
        page = await provider.fetch_page(
            ConnectionAccess("tok", {}),
            SyncObjectType.CONTACT,
            since=now - timedelta(seconds=1),
            page_token=token,
            page_size=2,
        )
        seen += [r.external_id for r in page.records]
        token = page.next_page_token
        if token is None:
            break
    assert seen == ["c0", "c1", "c2", "c3", "c4"]
    with pytest.raises(ProviderError) as bad:
        await provider.fetch_page(
            ConnectionAccess("tok", {}),
            SyncObjectType.CONTACT,
            since=now,
            page_token="not-a-number",
            page_size=2,
        )
    assert bad.value.code is ProviderErrorCode.INVALID_RESPONSE


async def test_hubspot_errors_are_normalized(crm: FakeCRM, http: httpx.AsyncClient) -> None:
    crm.hubspot.access_tokens.add("tok")
    provider = HubSpotProvider(http, integration_settings())
    access = ConnectionAccess("tok", {})
    fetch = lambda: provider.fetch_page(  # noqa: E731
        access, SyncObjectType.COMPANY, since=None, page_token=None, page_size=10
    )
    # Short rate limit: waited out transparently.
    crm.hubspot.fail("/crm", 429, {"errorType": "RATE_LIMIT"}, **{"Retry-After": "0"})
    assert (await fetch()).records == []
    # Long rate limit: surfaced as retryable with the provider's delay.
    crm.hubspot.fail("/crm", 429, {"errorType": "RATE_LIMIT"}, times=5, **{"Retry-After": "120"})
    with pytest.raises(ProviderError) as limited:
        await fetch()
    assert limited.value.code is ProviderErrorCode.RATE_LIMITED
    assert limited.value.retryable and limited.value.retry_after == 120
    crm.hubspot.failures.clear()
    for status, code in (
        (401, ProviderErrorCode.UNAUTHORIZED),
        (403, ProviderErrorCode.PERMISSION_DENIED),
        (503, ProviderErrorCode.UNAVAILABLE),
    ):
        crm.hubspot.fail("/crm", status, {"category": "X", "message": "contains jane@example.com"})
        with pytest.raises(ProviderError) as caught:
            await fetch()
        assert caught.value.code is code
        assert "jane@example.com" not in caught.value.message  # never echo provider text
    crm.hubspot.failures.append(("/crm", Failure(200, None)))
    with pytest.raises(ProviderError) as invalid:
        await fetch()
    assert invalid.value.code is ProviderErrorCode.INVALID_RESPONSE


async def test_network_failure_is_retryable(http: httpx.AsyncClient) -> None:
    def boom(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as client:
        provider = HubSpotProvider(client, integration_settings())
        with pytest.raises(ProviderError) as caught:
            await provider.fetch_page(
                ConnectionAccess("t", {}),
                SyncObjectType.COMPANY,
                since=None,
                page_token=None,
                page_size=1,
            )
    assert caught.value.code is ProviderErrorCode.UNAVAILABLE and caught.value.retryable


# --- Salesforce (mocked) -----------------------------------------------------------------------


async def test_salesforce_pkce_flow(crm: FakeCRM, http: httpx.AsyncClient) -> None:
    provider = SalesforceProvider(http, integration_settings())
    verifier = "v" * 64
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    url = provider.authorization_url(
        state="state-value", redirect_uri="http://cb", code_challenge=challenge
    )
    query = parse_qs(urlsplit(url).query)
    assert url.startswith("https://login.salesforce.com/services/oauth2/authorize?")
    assert query["code_challenge"] == [challenge] and query["code_challenge_method"] == ["S256"]
    assert query["response_type"] == ["code"]
    with pytest.raises(ProviderError):
        provider.authorization_url(state="s", redirect_uri="http://cb", code_challenge=None)

    crm.salesforce.challenges.append(challenge)
    tokens = await provider.exchange_code(
        code="sf-code", redirect_uri="http://cb", code_verifier=verifier
    )
    assert tokens.metadata == {"instance_url": SF_INSTANCE}
    assert tokens.expires_at is None  # Salesforce does not say; we refresh on 401
    assert crm.salesforce.token_requests[0]["code_verifier"] == verifier
    account = await provider.fetch_account(ConnectionAccess(tokens.access_token, tokens.metadata))
    assert account.external_account_id == crm.salesforce.org_id and account.name == "Acme Inc"

    # Wrong verifier -> rejected.
    crm.salesforce.valid_codes.add("sf-code-2")
    with pytest.raises(ProviderError) as wrong:
        await provider.exchange_code(
            code="sf-code-2", redirect_uri="http://cb", code_verifier="w" * 64
        )
    assert wrong.value.code is ProviderErrorCode.AUTH_REVOKED


async def test_salesforce_rejects_foreign_instance_urls(
    crm: FakeCRM, http: httpx.AsyncClient
) -> None:
    provider = SalesforceProvider(http, integration_settings())
    crm.salesforce.instance_url = "https://evil.example.com"
    verifier = "v" * 64
    crm.salesforce.challenges.append(
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    )
    with pytest.raises(ProviderError) as caught:
        await provider.exchange_code(
            code="sf-code", redirect_uri="http://cb", code_verifier=verifier
        )
    assert caught.value.code is ProviderErrorCode.INVALID_RESPONSE
    with pytest.raises(ProviderError):
        await provider.fetch_account(
            ConnectionAccess("t", {"instance_url": "https://evil.example.com"})
        )


async def test_salesforce_query_paging_and_soql(crm: FakeCRM, http: httpx.AsyncClient) -> None:
    now = datetime.now(UTC)
    crm.salesforce.access_tokens.add("tok")
    crm.salesforce.rows["Lead"] = [
        {
            "Id": f"00Q{i}",
            "FirstName": "L",
            "LastName": str(i),
            "Company": "X",
            "SystemModstamp": sf_stamp(now),
            "IsConverted": i == 2,
        }
        for i in range(5)
    ]
    provider = SalesforceProvider(http, integration_settings())
    access = ConnectionAccess("tok", {"instance_url": SF_INSTANCE})
    ids: list[str] = []
    page = await provider.fetch_page(
        access, SyncObjectType.LEAD, since=None, page_token=None, page_size=100
    )
    ids += [r.external_id for r in page.records]
    while page.next_page_token:
        page = await provider.fetch_page(
            access, SyncObjectType.LEAD, since=None, page_token=page.next_page_token, page_size=100
        )
        ids += [r.external_id for r in page.records]
    assert ids == ["00Q0", "00Q1", "00Q3", "00Q4"]  # converted lead excluded
    soql = crm.salesforce.queries[-1]
    assert "IsConverted = false" in soql and "ORDER BY SystemModstamp ASC, Id ASC" in soql
    incremental = provider.build_soql(
        SyncObjectType.COMPANY, datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
    )
    assert "SystemModstamp >= 2026-01-02T03:04:05.000Z" in incremental
    # A continuation URL pointing elsewhere is refused (no token sent anywhere else).
    with pytest.raises(ProviderError):
        await provider.fetch_page(
            access,
            SyncObjectType.LEAD,
            since=None,
            page_token="https://evil.example.com/x",
            page_size=1,
        )


async def test_salesforce_errors(crm: FakeCRM, http: httpx.AsyncClient) -> None:
    crm.salesforce.access_tokens.add("tok")
    provider = SalesforceProvider(http, integration_settings())
    access = ConnectionAccess("tok", {"instance_url": SF_INSTANCE})
    crm.salesforce.fail(
        "/services/data", 403, [{"errorCode": "REQUEST_LIMIT_EXCEEDED", "message": "x"}]
    )
    with pytest.raises(ProviderError) as limited:
        await provider.fetch_page(
            access, SyncObjectType.COMPANY, since=None, page_token=None, page_size=1
        )
    assert limited.value.code is ProviderErrorCode.RATE_LIMITED and limited.value.retryable
    with pytest.raises(ProviderError) as expired:
        await provider.fetch_page(
            ConnectionAccess("expired", {"instance_url": SF_INSTANCE}),
            SyncObjectType.COMPANY,
            since=None,
            page_token=None,
            page_size=1,
        )
    assert expired.value.code is ProviderErrorCode.UNAUTHORIZED
    with pytest.raises(ProviderError) as revoked:
        await provider.refresh("not-the-refresh-token", {})
    assert revoked.value.code is ProviderErrorCode.AUTH_REVOKED


# --- webhooks -----------------------------------------------------------------------------


def _signed(
    body: bytes,
    *,
    secret: str = "hs-secret",  # noqa: S107 - fake test secret
    ts: int | None = None,
) -> tuple[str, str]:
    timestamp = str(ts if ts is not None else int(datetime.now(UTC).timestamp() * 1000))
    return hubspot_signature(
        secret, "POST", "https://api.example.com/api/v1/webhooks/hubspot", body, timestamp
    ), timestamp


def test_hubspot_signature_verification() -> None:
    body = json.dumps(
        [{"eventId": 1, "portalId": 12345, "subscriptionType": "contact.creation"}]
    ).encode()
    signature, timestamp = _signed(body)
    kwargs = {
        "client_secret": "hs-secret",
        "method": "POST",
        "uri": "https://api.example.com/api/v1/webhooks/hubspot",
    }
    verify_hubspot_request(**kwargs, body=body, signature=signature, timestamp=timestamp)
    with pytest.raises(WebhookRejectedError):  # tampered body
        verify_hubspot_request(**kwargs, body=body + b" ", signature=signature, timestamp=timestamp)
    with pytest.raises(WebhookRejectedError):  # wrong secret
        bad, ts = _signed(body, secret="other")
        verify_hubspot_request(**kwargs, body=body, signature=bad, timestamp=ts)
    with pytest.raises(WebhookRejectedError):  # replay of an old request
        old_ts = int((datetime.now(UTC) - timedelta(minutes=6)).timestamp() * 1000)
        old, ts = _signed(body, ts=old_ts)
        verify_hubspot_request(**kwargs, body=body, signature=old, timestamp=ts)
    with pytest.raises(WebhookRejectedError):  # missing headers
        verify_hubspot_request(**kwargs, body=body, signature=None, timestamp=None)
    # HubSpot decodes some percent-encodings before signing.
    encoded = hubspot_signature("s", "POST", "https://h/p%3Aa?x=1", b"", "1")
    assert encoded == hubspot_signature("s", "POST", "https://h/p:a?x=1", b"", "1")


def test_hubspot_event_parsing() -> None:
    body = json.dumps(
        [
            {
                "eventId": 1,
                "portalId": 7,
                "subscriptionType": "company.propertyChange",
                "objectId": 9,
            },
            {"eventId": 2, "portalId": 7, "subscriptionType": "ticket.creation"},
            {"portalId": 7},  # no event id: ignored
        ]
    ).encode()
    events = parse_hubspot_events(body)
    assert [(e.event_id, e.object_type) for e in events] == [
        ("1", SyncObjectType.COMPANY),
        ("2", None),
    ]
    assert len(events[0].payload_hash) == 64
    with pytest.raises(ValueError):
        parse_hubspot_events(b'{"not": "a list"}')


def test_backoff_is_exponential_bounded_and_respects_retry_after() -> None:
    settings = make_settings(sync_retry_base_seconds=10, sync_retry_max_seconds=100)
    first, third = backoff_seconds(settings, 1, None), backoff_seconds(settings, 3, None)
    assert 10 <= first <= 20 and 40 <= third <= 50
    assert backoff_seconds(settings, 20, None) <= 110
    assert backoff_seconds(settings, 1, 500) == 500


# --- Salesforce Outbound Messages (synthetic messages, no live org) ---------------------

ORG_18 = "00D000000000001EAA"
ACCOUNT_ID = "001000000000001AAA"
CONTACT_ID = "003000000000001AAA"


def test_salesforce_outbound_message_is_parsed_into_change_signals() -> None:
    body = salesforce_outbound_message(
        ORG_18,
        [
            ("04l000000000001AAA", "Account", ACCOUNT_ID, {"Name": "Initech"}),
            ("04l000000000002AAA", "Contact", CONTACT_ID, {"Email": "p@initech.com"}),
            ("04l000000000003AAA", "Invoice__c", "a01000000000001AAA", {}),
        ],
        session_id="00D000000000001!SECRET-SESSION",
    )
    message = parse_salesforce_outbound(body)
    assert message.organization_id == ORG_18
    assert [(e.event_id, e.object_type, e.subscription_type) for e in message.events] == [
        ("04l000000000001AAA", SyncObjectType.COMPANY, "outbound.Account"),
        ("04l000000000002AAA", SyncObjectType.CONTACT, "outbound.Contact"),
        ("04l000000000003AAA", None, "outbound.Invoice__c"),  # not synced: ignored later
    ]
    # Nothing from the message body except identifiers is kept: no session id,
    # no field values (the hash covers ids only).
    assert "SECRET-SESSION" not in repr(message)
    assert "initech" not in repr(message).lower()
    changed_name = salesforce_outbound_message(
        ORG_18, [("04l000000000001AAA", "Account", ACCOUNT_ID, {"Name": "Other name"})]
    )
    assert (
        parse_salesforce_outbound(changed_name).events[0].payload_hash
        == message.events[0].payload_hash
    )
    assert "<Ack>true</Ack>" in SALESFORCE_ACK


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"not xml", "well-formed"),
        (
            b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "aaaa">]><x>&a;</x>',
            "DTD or entity",
        ),
        (b"<x/>", "SOAP envelope"),
        (
            b'<e:Envelope xmlns:e="http://schemas.xmlsoap.org/soap/envelope/"><e:Body>'
            b"<notifications/></e:Body></e:Envelope>",  # no Salesforce namespace
            "notifications element",
        ),
    ],
)
def test_salesforce_outbound_rejects_bad_documents(body: bytes, reason: str) -> None:
    with pytest.raises(ValueError, match=reason):
        parse_salesforce_outbound(body)


def test_salesforce_outbound_validates_ids_and_limits() -> None:
    def build(org: str, notes: list[tuple[str, str, str, dict[str, str]]]) -> bytes:
        return salesforce_outbound_message(org, notes)

    note = ("04l000000000001AAA", "Account", ACCOUNT_ID, {})
    with pytest.raises(ValueError, match="OrganizationId"):
        parse_salesforce_outbound(build("not-an-org-id", [note]))
    with pytest.raises(ValueError, match="1-100"):
        parse_salesforce_outbound(build(ORG_18, []))
    too_many = [
        (f"04l{i:012d}AAA", "Account", ACCOUNT_ID, {})
        for i in range(MAX_SALESFORCE_NOTIFICATIONS + 1)
    ]
    with pytest.raises(ValueError, match="1-100"):
        parse_salesforce_outbound(build(ORG_18, too_many))
    with pytest.raises(ValueError, match="valid Id"):
        parse_salesforce_outbound(build(ORG_18, [("bad id!", "Account", ACCOUNT_ID, {})]))
    with pytest.raises(ValueError, match="type or Id"):
        parse_salesforce_outbound(build(ORG_18, [("04l000000000001AAA", "Account", "x", {})]))
    # 15-character ids are valid too.
    assert parse_salesforce_outbound(build(ORG_18[:15], [note])).organization_id == ORG_18[:15]


def test_salesforce_ids_compare_on_their_15_character_form() -> None:
    assert same_salesforce_id(ORG_18, ORG_18[:15])
    assert same_salesforce_id(ORG_18[:15], ORG_18)
    assert not same_salesforce_id(ORG_18, "00D000000000002EAA")
    assert not same_salesforce_id(ORG_18.lower(), ORG_18)  # ids are case-sensitive
    assert not same_salesforce_id("", ORG_18)


def test_request_log_paths_never_contain_endpoint_secrets() -> None:
    secret = "A" * 43
    assert loggable_path(f"/api/v1/webhooks/salesforce/{secret}") == (
        "/api/v1/webhooks/salesforce/[redacted]"
    )
    assert loggable_path("/api/v1/webhooks/hubspot") == "/api/v1/webhooks/hubspot"
    assert loggable_path("/api/v1/companies") == "/api/v1/companies"


# --- Sprint 4A-2: CRM deals -> opportunities (mocked providers, synthetic data) -----------


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({"is_won": "true", "is_closed": "true"}, "won"),
        ({"is_won": True}, "won"),
        ({"is_lost": "true"}, "lost"),
        ({"is_closed": True, "is_won": False}, "lost"),
        ({"is_closed": "false"}, "open"),
        ({"is_won": "false", "is_lost": "false"}, "open"),
        ({"is_closed": True}, None),  # closed, but won or lost? unknown
        ({"is_won": "false"}, None),  # not won... could still be lost
        ({"is_won": "maybe"}, None),
        ({}, None),
        ({"stage": "closedwon"}, None),  # stage names never decide the outcome
    ],
)
def test_outcome_comes_only_from_outcome_flags(flags: dict[str, object], expected: str) -> None:
    assert _outcome(flags) == expected


def test_amounts_are_parsed_exactly_and_floats_are_refused() -> None:
    assert _decimal("1234567.89") == Decimal("1234567.89")
    assert _decimal(Decimal("0.10")) == Decimal("0.10")
    assert _decimal(5000) == Decimal("5000")
    assert _decimal(None) is None and _decimal("  ") is None
    for bad in ("abc", "NaN", "Infinity", 0.1, True):
        with pytest.raises(ValueError):
            _decimal(bad)


def test_close_dates_accept_iso_dates_datetimes_and_epoch_millis() -> None:
    assert _date("2027-03-31") == date(2027, 3, 31)
    assert _date("2027-03-31T23:30:00Z") == date(2027, 3, 31)
    assert _date("2027-03-31T23:30:00-05:00") == date(2027, 4, 1)  # normalized to UTC
    new_year = int(datetime(2027, 1, 1, tzinfo=UTC).timestamp() * 1000)
    assert _date(str(new_year)) == date(2027, 1, 1)
    assert _date(None) is None
    with pytest.raises(ValueError):
        _date("31/03/2027")


async def test_hubspot_deal_fields_distinguish_missing_from_cleared(
    crm: FakeCRM, http: httpx.AsyncClient
) -> None:
    crm.hubspot.access_tokens.add("tok")
    crm.hubspot.undefined_properties = {"deal_currency_code", "hs_is_closed"}  # this portal
    crm.hubspot.put(
        "deals",
        "d1",
        datetime.now(UTC),
        dealname="Big deal",
        amount="10",
        dealstage=None,
        hs_is_closed_won="false",
        _company="c9",
        _contact="p9",
    )
    provider = HubSpotProvider(http, integration_settings())
    page = await provider.fetch_page(
        ConnectionAccess("tok", {}),
        SyncObjectType.DEAL,
        since=None,
        page_token=None,
        page_size=10,
    )
    fields = page.records[0].fields
    assert "currency" not in fields and "is_closed" not in fields  # undefined -> unknown
    assert fields["stage"] is None  # defined but empty -> explicitly cleared
    assert fields["name"] == "Big deal" and fields["amount"] == "10"
    assert fields["is_won"] == "false"
    assert fields["company_external_id"] == "c9" and fields["contact_external_id"] == "p9"
    assert "probability" not in fields  # scale undocumented: never mapped
    assert ("GET", "/crm/v3/objects/deals") in crm.hubspot.calls


ASSOCIATIONS = "/crm/associations/2026-09/deals"


async def _deal_page(crm: FakeCRM, http: httpx.AsyncClient, *, full: bool = False) -> RecordPage:
    crm.hubspot.access_tokens.add("tok")
    return await HubSpotProvider(http, integration_settings()).fetch_page(
        ConnectionAccess("tok", {}),
        SyncObjectType.DEAL,
        since=None if full else datetime(2026, 1, 1, tzinfo=UTC),
        page_token=None,
        page_size=50,
    )


@pytest.mark.parametrize("full", [True, False])
async def test_hubspot_deal_links_are_read_by_every_sync(
    crm: FakeCRM, http: httpx.AsyncClient, full: bool
) -> None:
    now = datetime.now(UTC)
    crm.hubspot.put("deals", "d1", now, _company=["30", "4", "200"], _primary="200", _contact="7")
    crm.hubspot.put("deals", "d2", now, _company=["30", "4"], _contact=["12", "9"])
    crm.hubspot.put("deals", "d3", now)
    page = await _deal_page(crm, http, full=full)
    links = {
        r.external_id: (r.fields["company_external_id"], r.fields["contact_external_id"])
        for r in page.records
    }
    # The primary company; without one the lowest id (stable); None = "no association".
    assert links == {"d1": ("200", "7"), "d2": ("4", "9"), "d3": (None, None)}
    assert all(r.unknown_links == () and not r.retry_links for r in page.records)
    calls = [path for _, path in crm.hubspot.calls if path.startswith(ASSOCIATIONS)]
    assert calls == [  # one call per page and object, however many deals
        f"{ASSOCIATIONS}/companies/batch/read",
        f"{ASSOCIATIONS}/contacts/batch/read",
    ]


async def test_hubspot_links_are_only_read_for_deals(crm: FakeCRM, http: httpx.AsyncClient) -> None:
    await _deal_page(crm, http)  # an empty page
    crm.hubspot.put("contacts", "p1", datetime.now(UTC), firstname="Ada")
    await HubSpotProvider(http, integration_settings()).fetch_page(
        ConnectionAccess("tok", {}),
        SyncObjectType.CONTACT,
        since=None,
        page_token=None,
        page_size=50,
    )
    assert not [path for _, path in crm.hubspot.calls if path.startswith(ASSOCIATIONS)]


@pytest.mark.parametrize(
    ("errors", "silence", "unknown", "retry"),
    [
        (1, 0, (), False),  # answered when asked again
        (0, 1, (), False),
        (99, 0, ("company", "contact"), True),
        (0, 99, ("company", "contact"), False),  # not mentioned is not "no company"
    ],
)
async def test_hubspot_partial_association_answers(
    crm: FakeCRM,
    http: httpx.AsyncClient,
    errors: int,
    silence: int,
    unknown: tuple[str, ...],
    retry: bool,
) -> None:
    for deal_id in ("d1", "d2"):
        crm.hubspot.put("deals", deal_id, datetime.now(UTC), _company="c1", _contact="p1")
    crm.hubspot.association_errors = {"d1": errors}
    crm.hubspot.association_silence = {"d1": silence}
    first, second = (await _deal_page(crm, http)).records
    assert (first.unknown_links, first.retry_links) == (unknown, retry)
    assert ("company_external_id" in first.fields) == (not unknown)
    assert second.fields["company_external_id"] == "c1" and second.unknown_links == ()


async def test_a_failed_link_is_retried_even_if_the_second_answer_is_silent() -> None:
    error = {"category": "INTERNAL_ERROR", "context": {"fromObjectId": ["1"]}}
    answers = [
        {"status": "COMPLETE", "results": [], "errors": [error]},
        {"status": "COMPLETE", "results": []},
    ]
    transport = httpx.MockTransport(lambda _request: httpx.Response(207, json=answers.pop(0)))
    async with httpx.AsyncClient(transport=transport) as client:
        provider = HubSpotProvider(client, integration_settings())
        assert await provider._read_links("companies", {"1"}, {}) == ({}, {"1"})
    assert answers == []


async def test_hubspot_failed_association_request_fails_the_page(
    crm: FakeCRM, http: httpx.AsyncClient
) -> None:
    crm.hubspot.put("deals", "d1", datetime.now(UTC), _company="c1")
    crm.hubspot.fail(ASSOCIATIONS, 503)
    with pytest.raises(ProviderError) as failed:
        await _deal_page(crm, http)
    assert failed.value.retryable  # nothing stored, the job reads the page again


@pytest.mark.parametrize(
    ("data", "links", "failed"),
    [
        ({"results": [{"from": {"id": "1"}, "to": []}]}, {"1": None}, set()),
        # Answers that cannot be understood are unknown, never "none".
        ({"results": [{"from": {"id": "1"}}, "x", {"from": {"id": "9"}, "to": []}]}, {}, {"1"}),
        ({"results": [{"from": {"id": "1"}, "to": [{"id": "5"}]}]}, {}, {"1"}),
        # An error that names no deal concerns every deal without an answer.
        (
            {
                "results": [{"from": {"id": "1"}, "to": [{"toObjectId": 5}]}],
                "errors": [{"category": "INTERNAL_ERROR"}],
            },
            {"1": "5"},
            {"2"},
        ),
        # ... also one with an empty list, but not one HubSpot names as "none".
        (
            {
                "results": [{"from": {"id": "1"}, "to": []}],
                "errors": [
                    {"category": "INTERNAL_ERROR"},
                    {
                        "subCategory": "crm.associations.NO_ASSOCIATIONS_FOUND",
                        "context": {"fromObjectId": ["2"]},
                    },
                ],
            },
            {"2": None},
            {"1"},
        ),
        # An error about a deal outweighs an empty answer for it.
        (
            {
                "results": [{"from": {"id": "1"}, "to": []}],
                "errors": [{"category": "X", "context": {"ids": ["1"]}}],
            },
            {},
            {"1"},
        ),
    ],
)
def test_hubspot_association_answers_are_read_defensively(
    data: dict[str, Any], links: dict[str, str | None], failed: set[str]
) -> None:
    assert _parse_links({"status": "COMPLETE", **data}, {"1", "2"}) == (links, failed)


@pytest.mark.parametrize(
    "answer",
    [
        {"errors": ["boom"]},  # malformed errors
        {"errors": {"category": "X"}},
        {"errors": [{"category": "X", "context": "deal 1"}]},
        {"numErrors": 1},  # an error that is counted but not shown
        {"numErrors": 2, "errors": [{"subCategory": "crm.associations.NO_ASSOCIATIONS_FOUND"}]},
        {"status": "CANCELED"},
        {"status": "PROCESSING"},
        {"status": None},
        {"results": [{"from": {"id": "1"}, "to": [], "paging": {"next": {"after": "x"}}}]},
        {"results": [{"from": {"id": "1"}, "to": None}]},
        {"results": [{"from": {"id": "1"}, "to": [{"id": "5"}]}]},
    ],
)
def test_an_unreliable_answer_never_confirms_that_there_is_no_link(answer: dict[str, Any]) -> None:
    reliable = {"status": "COMPLETE", "results": [{"from": {"id": "1"}, "to": []}]}
    assert _parse_links(reliable, {"1"}) == ({"1": None}, set())
    # The link is kept, and the deal is read again.
    assert _parse_links({**reliable, **answer}, {"1"}) == ({}, {"1"})


def test_a_canceled_answer_is_not_used_at_all() -> None:
    results = [{"from": {"id": "1"}, "to": [{"toObjectId": 5}]}]
    assert _parse_links({"status": "CANCELED", "results": results}, {"1", "2"}) == ({}, {"1", "2"})


def test_an_empty_list_never_hides_a_link_of_the_same_answer() -> None:
    linked = {"from": {"id": "1"}, "to": [{"toObjectId": 5}]}
    empty: dict[str, Any] = {"from": {"id": "1"}, "to": []}
    for results in ([linked, empty], [empty, linked]):
        assert _parse_links({"status": "COMPLETE", "results": results}, {"1"}) == (
            {"1": "5"},
            set(),
        )


async def test_salesforce_opportunity_amounts_are_decimals_and_currency_is_detected(
    crm: FakeCRM, http: httpx.AsyncClient
) -> None:
    crm.salesforce.access_tokens.add("tok")
    crm.salesforce.rows["Opportunity"] = [
        {
            "Id": "006A",
            "Name": "X",
            "Amount": 1234567.89,
            "Probability": 33.3,
            "IsWon": False,
            "IsClosed": False,
            "SystemModstamp": sf_stamp(datetime.now(UTC)),
        },
    ]
    provider = SalesforceProvider(http, integration_settings())
    access = ConnectionAccess("tok", {"instance_url": SF_INSTANCE})
    single = await provider.fetch_page(
        access, SyncObjectType.DEAL, since=None, page_token=None, page_size=10
    )
    fields = single.records[0].fields
    assert fields["amount"] == Decimal("1234567.89") and isinstance(fields["amount"], Decimal)
    assert fields["probability"] == Decimal("33.3")
    assert "currency" not in fields  # single-currency org: the field is not even queried
    assert "contact_external_id" not in fields  # contact association deferred
    crm.salesforce.multi_currency = True
    crm.salesforce.rows["Opportunity"][0]["CurrencyIsoCode"] = "EUR"
    multi = await provider.fetch_page(
        access, SyncObjectType.DEAL, since=None, page_token=None, page_size=10
    )
    assert multi.records[0].fields["currency"] == "EUR"
    assert crm.salesforce.describe_calls == 2  # once per sync start


def test_hubspot_record_version_falls_back_to_updated_at(http: httpx.AsyncClient) -> None:
    """Buying-signal de-duplication (Sprint 4D-3) keys CRM changes on this
    version: hs_lastmodifieddate first, HubSpot's record updatedAt as fallback,
    None (-> transition skipped and reported) when neither exists."""
    provider = HubSpotProvider(http, integration_settings())
    records = provider._records(
        SyncObjectType.DEAL,
        {
            "results": [
                {
                    "id": "1",
                    "properties": {"hs_lastmodifieddate": "2026-11-20T10:00:00Z"},
                    "updatedAt": "2026-11-21T10:00:00Z",
                },
                {"id": "2", "properties": {}, "updatedAt": "2026-11-22T10:00:00.123Z"},
                {"id": "3", "properties": {"createdate": "2026-11-01T08:00:00Z"}},
            ]
        },
        "hs_lastmodifieddate",
    )
    assert [r.updated_at for r in records] == [
        datetime(2026, 11, 20, 10, tzinfo=UTC),
        datetime(2026, 11, 22, 10, 0, 0, 123000, tzinfo=UTC),
        None,
    ]
    assert records[2].fields["created_at"] == "2026-11-01T08:00:00Z"
