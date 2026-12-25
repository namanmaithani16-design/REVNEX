"""Salesforce connector (OAuth 2.0 web server flow with PKCE + REST API).

* Authorize: {login}/services/oauth2/authorize  response_type=code, client_id,
             redirect_uri, scope, state, code_challenge, code_challenge_method=S256
* Token:     POST {login}/services/oauth2/token (form): authorization_code with
             code_verifier + client_secret, or refresh_token. The response
             carries ``instance_url`` (the org's API host). Salesforce does not
             return an expiry; an expired session answers 401 and we refresh.
* Revoke:    POST {login}/services/oauth2/revoke  token=<refresh token>
* Data:      GET {instance_url}/services/data/{version}/query?q=<SOQL>, then
             follow ``nextRecordsUrl`` until ``done`` is true.
* Limits:    403 REQUEST_LIMIT_EXCEEDED when the org's API allocation is used
             up -> rescheduled with back-off. ``Sforce-Limit-Info`` reports usage.

PKCE: Salesforce recommends (and newer connected apps require) PKCE for this
flow, so it is always used.

Login URL (``SALESFORCE_LOGIN_URL``) and every ``instance_url`` must be HTTPS
Salesforce hosts, so a tampered token response cannot redirect our requests
(and the access token) to another server.
"""

import json
from collections.abc import Callable, Mapping
from datetime import datetime
from decimal import Decimal
from typing import Any
from urllib.parse import urlencode, urlsplit

import httpx

from app.core.config import Settings
from app.modules.integrations.models import SyncObjectType
from app.modules.integrations.providers.base import (
    AccountInfo,
    ConnectionAccess,
    ExternalRecord,
    IntegrationProvider,
    ObjectDescription,
    ProviderError,
    ProviderErrorCode,
    RecordPage,
    TokenSet,
    clean_str,
    int_or_raw,
    parse_timestamp,
)

_ALLOWED_HOST_SUFFIXES = (".salesforce.com", ".force.com", ".salesforce.mil", ".cloudforce.com")

# object type -> (sObject, fields, extra WHERE condition)
_OBJECTS: dict[SyncObjectType, tuple[str, list[str], str | None]] = {
    SyncObjectType.COMPANY: (
        "Account",
        [
            "Id",
            "Name",
            "Website",
            "Industry",
            "NumberOfEmployees",
            "BillingCountry",
            "Description",
            "SystemModstamp",
        ],
        None,
    ),
    SyncObjectType.CONTACT: (
        "Contact",
        ["Id", "FirstName", "LastName", "Email", "Phone", "Title", "AccountId", "SystemModstamp"],
        None,
    ),
    SyncObjectType.LEAD: (
        "Lead",
        [
            "Id",
            "FirstName",
            "LastName",
            "Email",
            "Phone",
            "Title",
            "Company",
            "LeadSource",
            "SystemModstamp",
        ],
        # Converted leads already exist as Contacts/Accounts: importing them
        # as leads would create duplicates.
        "IsConverted = false",
    ),
    SyncObjectType.DEAL: (
        "Opportunity",
        [
            "Id",
            "Name",
            "Amount",
            "StageName",
            "CloseDate",
            "Probability",
            "IsClosed",
            "IsWon",
            "AccountId",
            "SystemModstamp",
            # Creation time in Salesforce (Sprint 4D-3, buying signals).
            "CreatedDate",
        ],
        None,
    ),
}


def _is_salesforce_host(url: str) -> bool:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    return parts.scheme == "https" and any(host.endswith(s) for s in _ALLOWED_HOST_SUFFIXES)


def _error(response: httpx.Response) -> ProviderError:
    status = response.status_code
    code = ""
    try:
        body = response.json()
        if isinstance(body, list) and body and isinstance(body[0], dict):
            code = str(body[0].get("errorCode") or "")
        elif isinstance(body, dict):
            code = str(body.get("error") or body.get("errorCode") or "")
    except ValueError:
        pass
    label = f"Salesforce API error {status}" + (f" ({code[:60]})" if code else "")
    if code == "REQUEST_LIMIT_EXCEEDED":
        return ProviderError(
            ProviderErrorCode.RATE_LIMITED, label, status_code=status, retry_after=900.0
        )
    if code == "invalid_grant":
        return ProviderError(ProviderErrorCode.AUTH_REVOKED, label, status_code=status)
    if status == 401:
        return ProviderError(ProviderErrorCode.UNAUTHORIZED, label, status_code=status)
    if status == 403:
        return ProviderError(ProviderErrorCode.PERMISSION_DENIED, label, status_code=status)
    if status == 404:
        return ProviderError(ProviderErrorCode.NOT_FOUND, label, status_code=status)
    if status == 429:
        return ProviderError(
            ProviderErrorCode.RATE_LIMITED, label, status_code=status, retry_after=60.0
        )
    if status >= 500:
        return ProviderError(ProviderErrorCode.UNAVAILABLE, label, status_code=status)
    return ProviderError(ProviderErrorCode.BAD_REQUEST, label, status_code=status)


def _token_error(response: httpx.Response) -> ProviderError:
    error = _error(response)
    if response.status_code in (400, 401) and error.code is not ProviderErrorCode.RATE_LIMITED:
        return ProviderError(
            ProviderErrorCode.AUTH_REVOKED,
            "Salesforce rejected the authorization (code or refresh token invalid)",
            status_code=response.status_code,
        )
    return error


# Salesforce field -> (neutral field, parser) per object, presence semantics (see
# ExternalRecord). The company domain is derived from the website by the
# ingestion engine.
_RECORD_FIELDS: dict[SyncObjectType, dict[str, tuple[str, Callable[[Any], Any]]]] = {
    SyncObjectType.COMPANY: {
        "Name": ("name", clean_str),
        "Website": ("website", clean_str),
        "Industry": ("industry", clean_str),
        "NumberOfEmployees": ("employee_count", int_or_raw),
        "BillingCountry": ("country", clean_str),
        "Description": ("description", clean_str),
    },
    SyncObjectType.CONTACT: {
        "FirstName": ("first_name", clean_str),
        "LastName": ("last_name", clean_str),
        "Email": ("email", clean_str),
        "Phone": ("phone", clean_str),
        "Title": ("job_title", clean_str),
        "AccountId": ("company_external_id", clean_str),
    },
    SyncObjectType.LEAD: {
        "FirstName": ("first_name", clean_str),
        "LastName": ("last_name", clean_str),
        "Email": ("email", clean_str),
        "Phone": ("phone", clean_str),
        "Title": ("job_title", clean_str),
        "Company": ("company_name", clean_str),
        "LeadSource": ("source_detail", clean_str),
    },
}


def _normalize(object_type: SyncObjectType, row: Mapping[str, Any]) -> dict[str, Any]:
    # Only fields Salesforce returned; queried-but-empty ones are null (= cleared).
    if object_type is SyncObjectType.DEAL:
        # Raw values: Amount / Probability are Decimals (exact JSON parsing).
        return {field: row[name] for name, field in _OPPORTUNITY_FIELDS.items() if name in row}
    if object_type in _RECORD_FIELDS:
        return {
            field: parse(row[name])
            for name, (field, parse) in _RECORD_FIELDS[object_type].items()
            if name in row
        }
    raise ProviderError(ProviderErrorCode.UNSUPPORTED, f"Salesforce does not sync {object_type}")


# Salesforce Opportunity field -> neutral opportunity field. Probability is
# Salesforce's 0-100 percentage. IsWon / IsClosed decide the outcome; the
# stage name is kept only as a label. CurrencyIsoCode exists only in
# multi-currency orgs and is queried only when the describe call lists it.
# OwnerId is not mapped (CRM users are not REVNEX users); the contact is not
# mapped (no verified association field; deferred).
_OPPORTUNITY_FIELDS = {
    "Name": "name",
    "Amount": "amount",
    "CurrencyIsoCode": "currency",
    "StageName": "stage",
    "CloseDate": "close_date",
    "Probability": "probability",
    "IsWon": "is_won",
    "IsClosed": "is_closed",
    "AccountId": "company_external_id",
    "CreatedDate": "created_at",
}


def _soql_datetime(value: datetime) -> str:
    return value.strftime("%Y-%m-%dT%H:%M:%S.") + f"{value.microsecond // 1000:03d}Z"


class SalesforceProvider(IntegrationProvider):
    key = "salesforce"
    display_name = "Salesforce"
    description = "Import accounts, contacts, leads and opportunities from Salesforce."
    uses_pkce = True
    # Outbound Messages to a per-connection secret URL (see webhooks.py).
    supports_webhooks = True
    supports_webhook_endpoint = True

    def __init__(self, http: httpx.AsyncClient, settings: Settings) -> None:
        super().__init__(http)
        self.client_id = settings.salesforce_client_id
        self.client_secret = (
            settings.salesforce_client_secret.get_secret_value()
            if settings.salesforce_client_secret
            else None
        )
        self.scopes = " ".join(settings.salesforce_scopes.split())
        self.login_url = str(settings.salesforce_login_url).rstrip("/")
        self.api_version = settings.salesforce_api_version

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def objects(self) -> list[ObjectDescription]:
        return [
            ObjectDescription(SyncObjectType.COMPANY, "Accounts", "company", "Salesforce Accounts"),
            ObjectDescription(SyncObjectType.CONTACT, "Contacts", "contact", "Salesforce Contacts"),
            ObjectDescription(SyncObjectType.LEAD, "Leads", "lead", "Unconverted Salesforce Leads"),
            ObjectDescription(
                SyncObjectType.DEAL,
                "Opportunities",
                "opportunity",
                "Imported as REVNEX opportunities (Sprint 4A-2)",
            ),
        ]

    def _require_config(self) -> tuple[str, str]:
        if not self.client_id or not self.client_secret:
            raise ProviderError(ProviderErrorCode.NOT_CONFIGURED, "Salesforce is not configured")
        return self.client_id, self.client_secret

    # --- OAuth -----------------------------------------------------------------------

    def authorization_url(
        self, *, state: str, redirect_uri: str, code_challenge: str | None
    ) -> str:
        client_id, _ = self._require_config()
        if not code_challenge:
            raise ProviderError(ProviderErrorCode.BAD_REQUEST, "Salesforce requires PKCE")
        query = urlencode(
            {
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": self.scopes,
                "state": state,
                "code_challenge": code_challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{self.login_url}/services/oauth2/authorize?{query}"

    def _tokens(self, data: Mapping[str, Any], fallback_refresh: str | None) -> TokenSet:
        access = data.get("access_token")
        instance_url = clean_str(data.get("instance_url"))
        if not isinstance(access, str) or not access or not instance_url:
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE,
                "Salesforce returned an incomplete token response",
            )
        if not _is_salesforce_host(instance_url):
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, "Salesforce returned an unexpected instance URL"
            )
        return TokenSet(
            access_token=access,
            refresh_token=clean_str(data.get("refresh_token")) or fallback_refresh,
            expires_at=None,
            metadata={"instance_url": instance_url.rstrip("/")},
        )

    async def exchange_code(
        self, *, code: str, redirect_uri: str, code_verifier: str | None
    ) -> TokenSet:
        client_id, client_secret = self._require_config()
        if not code_verifier:
            raise ProviderError(ProviderErrorCode.BAD_REQUEST, "Salesforce requires PKCE")
        response = await self._send(
            "POST",
            f"{self.login_url}/services/oauth2/token",
            error_mapper=_token_error,
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
                "code_verifier": code_verifier,
            },
        )
        return self._tokens(self._json(response, "Salesforce"), None)

    async def refresh(self, refresh_token: str, metadata: Mapping[str, Any]) -> TokenSet:
        client_id, client_secret = self._require_config()
        response = await self._send(
            "POST",
            f"{self.login_url}/services/oauth2/token",
            error_mapper=_token_error,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )
        return self._tokens(self._json(response, "Salesforce"), refresh_token)

    async def revoke(self, refresh_token: str, metadata: Mapping[str, Any]) -> None:
        await self._send(
            "POST",
            f"{self.login_url}/services/oauth2/revoke",
            error_mapper=_error,
            data={"token": refresh_token},
        )

    # --- account / data -----------------------------------------------------------------

    def _instance(self, access: ConnectionAccess) -> str:
        instance_url = str(access.metadata.get("instance_url") or "")
        if not _is_salesforce_host(instance_url):
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE,
                "Connection has no valid Salesforce instance URL",
            )
        return instance_url.rstrip("/")

    async def _query(self, access: ConnectionAccess, url: str, **kwargs: Any) -> dict[str, Any]:
        response = await self._send(
            "GET",
            url,
            error_mapper=_error,
            headers={"Authorization": f"Bearer {access.access_token}"},
            **kwargs,
        )
        try:
            # parse_float=Decimal: amounts stay exact (no binary floating point).
            data = json.loads(response.content, parse_float=Decimal)
        except ValueError as exc:  # e.g. a body that was cut off
            raise ProviderError(
                ProviderErrorCode.INCOMPLETE_RESPONSE, "Salesforce returned unreadable JSON"
            ) from exc
        if not isinstance(data, dict):
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, "Salesforce returned an unexpected shape"
            )
        return data

    async def _opportunity_has_currency(self, access: ConnectionAccess, base: str) -> bool:
        """Multi-currency orgs have Opportunity.CurrencyIsoCode; others do not,
        and querying a missing field fails the whole SOQL query. One describe
        call per sync job decides. A describe that fails for a non-auth reason
        means "no currency field" (amounts are then kept, currency unknown)."""
        try:
            data = await self._query(
                access, f"{base}/services/data/{self.api_version}/sobjects/Opportunity/describe"
            )
        except ProviderError as exc:
            if exc.code in (ProviderErrorCode.BAD_REQUEST, ProviderErrorCode.NOT_FOUND):
                return False
            raise
        fields = data.get("fields")
        return isinstance(fields, list) and any(
            isinstance(f, dict) and f.get("name") == "CurrencyIsoCode" for f in fields
        )

    async def fetch_account(self, access: ConnectionAccess) -> AccountInfo:
        base = self._instance(access)
        data = await self._query(
            access,
            f"{base}/services/data/{self.api_version}/query",
            params={"q": "SELECT Id, Name FROM Organization LIMIT 1"},
        )
        records = data.get("records")
        if not isinstance(records, list) or not records or not isinstance(records[0], dict):
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, "Salesforce did not return the organization"
            )
        org = records[0]
        org_id = clean_str(org.get("Id"))
        if not org_id:
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, "Salesforce organization has no Id"
            )
        return AccountInfo(
            external_account_id=org_id,
            name=clean_str(org.get("Name")),
            metadata={"instance_url": base, "api_version": self.api_version},
        )

    def build_soql(
        self,
        object_type: SyncObjectType,
        since: datetime | None,
        extra_fields: tuple[str, ...] = (),
    ) -> str:
        sobject, base_fields, condition = _OBJECTS[object_type]
        fields = [*base_fields, *extra_fields]
        conditions = [c for c in (condition,) if c]
        if since is not None:
            # >= (not >): re-reading a boundary record is harmless (idempotent),
            # missing one is not.
            conditions.append(f"SystemModstamp >= {_soql_datetime(since)}")
        where = f" WHERE {' AND '.join(conditions)}" if conditions else ""
        # SOQL built only from the constants above and a formatted datetime:
        # no user input ever reaches it.
        select_list = ", ".join(fields)
        order = "ORDER BY SystemModstamp ASC, Id ASC"
        return f"SELECT {select_list} FROM {sobject}{where} {order}"  # noqa: S608

    async def fetch_page(
        self,
        access: ConnectionAccess,
        object_type: SyncObjectType,
        *,
        since: datetime | None,
        page_token: str | None,
        page_size: int,
    ) -> RecordPage:
        if object_type not in _OBJECTS:
            raise ProviderError(
                ProviderErrorCode.UNSUPPORTED, f"Salesforce does not sync {object_type}"
            )
        base = self._instance(access)
        if page_token:
            # Only follow continuation links on the same instance's data API.
            if not page_token.startswith(f"/services/data/{self.api_version}/query/"):
                raise ProviderError(
                    ProviderErrorCode.INVALID_RESPONSE, "Unexpected Salesforce continuation URL"
                )
            data = await self._query(access, f"{base}{page_token}")
        else:
            extra: tuple[str, ...] = ()
            if object_type is SyncObjectType.DEAL and await self._opportunity_has_currency(
                access, base
            ):
                extra = ("CurrencyIsoCode",)
            data = await self._query(
                access,
                f"{base}/services/data/{self.api_version}/query",
                params={"q": self.build_soql(object_type, since, extra)},
            )
        rows = data.get("records")
        if not isinstance(rows, list):
            raise ProviderError(
                ProviderErrorCode.INCOMPLETE_RESPONSE, "Salesforce returned no records list"
            )
        records: list[ExternalRecord] = []
        for row in rows:
            if not isinstance(row, dict) or not clean_str(row.get("Id")):
                raise ProviderError(
                    ProviderErrorCode.INVALID_RESPONSE, "Salesforce returned a record without an Id"
                )
            records.append(
                ExternalRecord(
                    object_type=object_type,
                    external_id=str(row["Id"]),
                    updated_at=parse_timestamp(row.get("SystemModstamp")),
                    fields=_normalize(object_type, row),
                )
            )
        next_url = clean_str(data.get("nextRecordsUrl"))
        done = data.get("done") is True
        if not done and next_url is None:
            # Never take a missing part for the end: the cursor would pass the
            # records that were not sent.
            raise ProviderError(
                ProviderErrorCode.INCOMPLETE_RESPONSE,
                "Salesforce did not say where the remaining records are",
            )
        return RecordPage(records=records, next_page_token=None if done else next_url)
