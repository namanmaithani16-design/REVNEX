"""HubSpot connector (OAuth 2.0 + CRM v3 objects API).

Endpoints used (HubSpot developer docs, checked 2026-11):

* Authorize:   https://app.hubspot.com/oauth/authorize
               (client_id, redirect_uri, scope [space-separated], state)
* Token:       POST https://api.hubapi.com/oauth/2026-09/token   (form-encoded;
               grant_type=authorization_code | refresh_token). Version 2026-09
               is HubSpot's current OAuth API (re-checked 2026-11-28; same
               parameters as 2026-03). The v1 endpoint is deprecated
               (removal announced for 2027-02-16).
* Introspect:  POST https://api.hubapi.com/oauth/2026-09/token/introspect
               -> hub_id, hub_domain, scopes of the access token
* Revoke:      POST https://api.hubapi.com/oauth/2026-09/token/revoke
* Full sync:   GET  /crm/v3/objects/{companies|contacts|deals}
               ?limit&after&properties  (paging.next.after)
* Incremental: POST /crm/v3/objects/{type}/search, filter + sort on the
               last-modified property, max 200 per page and 10,000 results per
               query (we re-query from the newest timestamp after that);
               ``after`` is sent as an integer. HubSpot's current search guide
               documents the date-versioned path /crm/objects/2026-09/{type}/search;
               its versioning guide states the v3 paths remain supported.
* Deal links:  POST /crm/associations/2026-09/deals/{companies|contacts}/batch/read
               for every page of deals, full and incremental (max 1,000 ids per
               call; search results carry no associations, and the list endpoint
               does not name the primary company). How a PARTIAL answer looks is
               not described in HubSpot's guide: see ``_parse_links``.
* Rate limits: 110 requests / 10 s per account for public apps; search is
               5 requests / s. A 429 is retried after a short wait or the job is
               rescheduled (``ProviderErrorCode.RATE_LIMITED``).

PKCE: HubSpot's OAuth documentation does not describe PKCE, so it is not
used; the authorization code is protected by the client secret and the
one-time, user-bound ``state``.
"""

import dataclasses
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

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
    retry_after_seconds,
)

ASSOCIATIONS_PATH = "/crm/associations/2026-09"
DEAL_TO_PRIMARY_COMPANY = 5  # association type id (HubSpot's associations guide)
TOKEN_PATH = "/oauth/2026-09/token"  # noqa: S105 - a URL path, not a secret
INTROSPECT_PATH = "/oauth/2026-09/token/introspect"
REVOKE_PATH = "/oauth/2026-09/token/revoke"
SEARCH_RESULT_CAP = 10_000
LIST_PAGE_MAX = 100
SEARCH_PAGE_MAX = 200

_OBJECTS: dict[SyncObjectType, tuple[str, str, list[str]]] = {
    # object type -> (HubSpot object, last-modified property, properties to fetch)
    SyncObjectType.COMPANY: (
        "companies",
        "hs_lastmodifieddate",
        [
            "name",
            "domain",
            "website",
            "industry",
            "numberofemployees",
            "country",
            "description",
            "hs_lastmodifieddate",
        ],
    ),
    SyncObjectType.CONTACT: (
        "contacts",
        "lastmodifieddate",
        [
            "firstname",
            "lastname",
            "email",
            "phone",
            "jobtitle",
            "associatedcompanyid",
            "lastmodifieddate",
        ],
    ),
    SyncObjectType.DEAL: (
        "deals",
        "hs_lastmodifieddate",
        [
            "dealname",
            "amount",
            "deal_currency_code",
            "dealstage",
            "pipeline",
            "closedate",
            # Outcome (Sprint 4A-2). Internal names NOT confirmed against the
            # docs (HubSpot's help pages show only the labels "Is Closed Won"
            # / "Is closed lost"); HubSpot ignores requested properties that do
            # not exist, so a wrong name cannot break the sync: the outcome is
            # then reported as unknown.
            "hs_is_closed_won",
            "hs_is_closed_lost",
            "hs_is_closed",
            "hs_lastmodifieddate",
            # Creation time in HubSpot (Sprint 4D-3, buying signals). A default
            # HubSpot property; if an account does not return it the deal
            # simply never counts as "new" (never REVNEX's import time).
            "createdate",
        ],
    ),
}

# HubSpot deal property -> neutral opportunity field (presence semantics, see
# ExternalRecord). Probability is deliberately NOT mapped: the scale of the
# deal's "Deal probability" property is not documented (only pipeline-stage
# metadata is documented as 0.0-1.0), so REVNEX stores NULL rather than guess.
_DEAL_PROPERTIES = {
    "dealname": "name",
    "amount": "amount",
    "deal_currency_code": "currency",  # only in multi-currency accounts (documented)
    "dealstage": "stage",  # the stage's internal id (labels need the pipelines API)
    "pipeline": "pipeline",
    "closedate": "close_date",  # documented: expected OR actual close date
    "hs_is_closed_won": "is_won",
    "hs_is_closed_lost": "is_lost",
    "hs_is_closed": "is_closed",
    "createdate": "created_at",
}


def _error(response: httpx.Response) -> ProviderError:
    status = response.status_code
    category = ""
    try:
        body = response.json()
        if isinstance(body, dict):
            # Only HubSpot's error *category*/code: never the message text,
            # which may echo record data.
            category = str(body.get("category") or body.get("error") or body.get("errorType") or "")
    except ValueError:
        pass
    label = f"HubSpot API error {status}" + (f" ({category[:60]})" if category else "")
    if status == 429:
        return ProviderError(
            ProviderErrorCode.RATE_LIMITED,
            label,
            status_code=status,
            retry_after=retry_after_seconds(response) or 10.0,
        )
    if status == 400 and category in ("invalid_grant", "BAD_REFRESH_TOKEN", "BAD_AUTH_CODE"):
        return ProviderError(ProviderErrorCode.AUTH_REVOKED, label, status_code=status)
    if status == 401:
        return ProviderError(ProviderErrorCode.UNAUTHORIZED, label, status_code=status)
    if status == 403:
        return ProviderError(ProviderErrorCode.PERMISSION_DENIED, label, status_code=status)
    if status == 404:
        return ProviderError(ProviderErrorCode.NOT_FOUND, label, status_code=status)
    if status >= 500:
        return ProviderError(ProviderErrorCode.UNAVAILABLE, label, status_code=status)
    return ProviderError(ProviderErrorCode.BAD_REQUEST, label, status_code=status)


def _token_error(response: httpx.Response) -> ProviderError:
    # The token endpoint answers 400 for a bad/expired code or revoked refresh token.
    error = _error(response)
    if response.status_code in (400, 401) and error.code is not ProviderErrorCode.RATE_LIMITED:
        return ProviderError(
            ProviderErrorCode.AUTH_REVOKED,
            "HubSpot rejected the authorization (code or refresh token invalid)",
            status_code=response.status_code,
        )
    return error


def _int_or_none(value: Any) -> int | None:
    try:
        return int(Decimal(str(value))) if value not in (None, "") else None
    except (InvalidOperation, ValueError):
        return None


def _industry(value: Any) -> str | None:
    # HubSpot industries are enum codes like COMPUTER_SOFTWARE.
    text_value = clean_str(value)
    return text_value.replace("_", " ").title() if text_value else None


# HubSpot property -> (neutral field, parser), presence semantics as for deals.
_COMPANY_PROPERTIES: dict[str, tuple[str, Callable[[Any], Any]]] = {
    "name": ("name", clean_str),
    "domain": ("domain", clean_str),
    "website": ("website", clean_str),
    "industry": ("industry", _industry),
    "numberofemployees": ("employee_count", int_or_raw),
    "country": ("country", clean_str),
    "description": ("description", clean_str),
}
_CONTACT_PROPERTIES: dict[str, tuple[str, Callable[[Any], Any]]] = {
    "firstname": ("first_name", clean_str),
    "lastname": ("last_name", clean_str),
    "email": ("email", clean_str),
    "phone": ("phone", clean_str),
    "jobtitle": ("job_title", clean_str),
    "associatedcompanyid": ("company_external_id", clean_str),
}


def _normalize(object_type: SyncObjectType, props: Mapping[str, Any]) -> dict[str, Any]:
    # Only properties HubSpot actually returned: a defined-but-empty one is
    # returned as null (= cleared), an undefined one is omitted (= unknown).
    if object_type is SyncObjectType.DEAL:
        return {
            field: clean_str(props[prop])
            for prop, field in _DEAL_PROPERTIES.items()
            if prop in props
        }
    if object_type in (SyncObjectType.COMPANY, SyncObjectType.CONTACT):
        properties = (
            _COMPANY_PROPERTIES if object_type is SyncObjectType.COMPANY else _CONTACT_PROPERTIES
        )
        return {
            field: parse(props[prop])
            for prop, (field, parse) in properties.items()
            if prop in props
        }
    raise ProviderError(ProviderErrorCode.UNSUPPORTED, f"HubSpot does not sync {object_type}")


def _is_primary(association: Mapping[str, Any]) -> bool:
    types = association.get("associationTypes")
    return isinstance(types, list) and any(
        isinstance(kind, dict)
        and kind.get("category") == "HUBSPOT_DEFINED"
        and (kind.get("typeId") == DEAL_TO_PRIMARY_COMPANY or kind.get("label") == "Primary")
        for kind in types
    )


def _pick_link(associations: list[Any]) -> str | None:
    """The primary record, else the lowest id: the order of HubSpot's answer is
    not documented, and a link must not change from one sync to the next."""
    named = [
        (not _is_primary(item), len(record_id), record_id)
        for item in associations
        if isinstance(item, dict) and (record_id := clean_str(item.get("toObjectId")))
    ]
    return min(named)[2] if named else None


def _error_ids(error: Mapping[str, Any]) -> set[str]:
    """The deals an error of a partial answer is about."""
    context = error.get("context")
    ids: set[str] = set()
    if isinstance(context, dict):
        for key in ("fromObjectId", "fromObjectIds", "id", "ids"):
            value = context.get(key)
            ids.update(str(v) for v in (value if isinstance(value, list) else [value]) if v)
    return ids


def _parse_links(
    data: Mapping[str, Any], requested: set[str]
) -> tuple[dict[str, str | None], set[str]]:
    """``(links, failed)`` of one batch answer.

    ``links``: deal id -> linked record id, or None when HubSpot CONFIRMS there
    is none: its "no associations found" error for that deal, or an empty list
    in a complete answer without anything unexplained. ``failed``: deals this
    answer should have covered but does not (an error, or an incomplete or
    malformed answer). A deal in neither was not mentioned at all: also
    unknown, never "no company"."""
    results = data.get("results")
    if not isinstance(results, list):
        raise ProviderError(
            ProviderErrorCode.INVALID_RESPONSE, "HubSpot returned no association results"
        )
    status = data.get("status")
    if status not in (None, "COMPLETE"):  # e.g. CANCELED: it may lack anything
        return {}, set(requested)
    links: dict[str, str] = {}
    empty: set[str] = set()
    failed: set[str] = set()
    for result in results:
        source = result.get("from") if isinstance(result, dict) else None
        deal_id = clean_str(source.get("id")) if isinstance(source, dict) else None
        if deal_id is None or deal_id not in requested:
            continue
        associations = result.get("to")
        picked = _pick_link(associations) if isinstance(associations, list) else None
        if picked is not None:
            links[deal_id] = picked
        elif associations == [] and not result.get("paging"):
            empty.add(deal_id)
        else:
            failed.add(deal_id)  # unreadable, or more pages follow an empty one

    errors = data.get("errors")
    entries = errors if isinstance(errors, list) else []
    said_none: set[str] = set()
    # Anything that may concern a deal without telling which one.
    unexplained = (
        status is None
        or (errors is not None and not isinstance(errors, list))
        or data.get("numErrors", len(entries)) != len(entries)
    )
    for error in entries:
        ids = _error_ids(error) & requested if isinstance(error, dict) else set()
        if isinstance(error, dict) and str(error.get("subCategory") or "").endswith(
            "NO_ASSOCIATIONS_FOUND"
        ):
            said_none |= ids
        elif ids:
            failed |= ids
        else:
            unexplained = True
    if unexplained:
        # An empty list proves nothing now, and a missing deal may be the failed one.
        failed |= requested - links.keys() - said_none
    none = (empty | said_none) - failed - links.keys()
    found = {deal_id: link for deal_id, link in links.items() if deal_id not in failed}
    return found | dict.fromkeys(none), failed


class HubSpotProvider(IntegrationProvider):
    key = "hubspot"
    display_name = "HubSpot"
    description = "Import companies, contacts and deals from HubSpot CRM."
    uses_pkce = False
    supports_webhooks = True

    def __init__(self, http: httpx.AsyncClient, settings: Settings) -> None:
        super().__init__(http)
        self.client_id = settings.hubspot_client_id
        self.client_secret = (
            settings.hubspot_client_secret.get_secret_value()
            if settings.hubspot_client_secret
            else None
        )
        self.scopes = " ".join(settings.hubspot_scopes.split())
        self.authorize_base = str(settings.hubspot_authorize_url)
        self.api_base = str(settings.hubspot_api_base_url).rstrip("/")

    def is_configured(self) -> bool:
        return bool(self.client_id and self.client_secret)

    def objects(self) -> list[ObjectDescription]:
        return [
            ObjectDescription(SyncObjectType.COMPANY, "Companies", "company", "HubSpot companies"),
            ObjectDescription(SyncObjectType.CONTACT, "Contacts", "contact", "HubSpot contacts"),
            ObjectDescription(
                SyncObjectType.DEAL,
                "Deals",
                "opportunity",
                "Imported as REVNEX opportunities (Sprint 4A-2)",
            ),
        ]

    def _require_config(self) -> tuple[str, str]:
        if not self.client_id or not self.client_secret:
            raise ProviderError(ProviderErrorCode.NOT_CONFIGURED, "HubSpot is not configured")
        return self.client_id, self.client_secret

    # --- OAuth -----------------------------------------------------------------------

    def authorization_url(
        self, *, state: str, redirect_uri: str, code_challenge: str | None
    ) -> str:
        client_id, _ = self._require_config()
        query = urlencode(
            {
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "scope": self.scopes,
                "state": state,
            }
        )
        return f"{self.authorize_base}?{query}"

    async def _token_request(self, form: dict[str, str]) -> TokenSet:
        response = await self._send(
            "POST", f"{self.api_base}{TOKEN_PATH}", error_mapper=_token_error, data=form
        )
        data = self._json(response, "HubSpot")
        access = data.get("access_token")
        if not isinstance(access, str) or not access:
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, "HubSpot returned no access token"
            )
        expires_in = _int_or_none(data.get("expires_in"))
        return TokenSet(
            access_token=access,
            refresh_token=clean_str(data.get("refresh_token")),
            expires_at=(datetime.now(UTC) + timedelta(seconds=expires_in) if expires_in else None),
        )

    async def exchange_code(
        self, *, code: str, redirect_uri: str, code_verifier: str | None
    ) -> TokenSet:
        client_id, client_secret = self._require_config()
        return await self._token_request(
            {
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect_uri,
                "client_id": client_id,
                "client_secret": client_secret,
            }
        )

    async def refresh(self, refresh_token: str, metadata: Mapping[str, Any]) -> TokenSet:
        client_id, client_secret = self._require_config()
        tokens = await self._token_request(
            {
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": client_id,
                "client_secret": client_secret,
            }
        )
        if tokens.refresh_token is None:  # HubSpot keeps the same refresh token
            return TokenSet(tokens.access_token, refresh_token, tokens.expires_at, tokens.metadata)
        return tokens

    async def revoke(self, refresh_token: str, metadata: Mapping[str, Any]) -> None:
        client_id, client_secret = self._require_config()
        await self._send(
            "POST",
            f"{self.api_base}{REVOKE_PATH}",
            error_mapper=_error,
            data={
                "token": refresh_token,
                "token_type_hint": "refresh_token",
                "client_id": client_id,
                "client_secret": client_secret,
            },
        )

    # --- account / data -----------------------------------------------------------------

    async def fetch_account(self, access: ConnectionAccess) -> AccountInfo:
        client_id, client_secret = self._require_config()
        response = await self._send(
            "POST",
            f"{self.api_base}{INTROSPECT_PATH}",
            error_mapper=_error,
            data={
                "client_id": client_id,
                "client_secret": client_secret,
                "token": access.access_token,
                "token_type_hint": "access_token",
            },
        )
        data = self._json(response, "HubSpot")
        if data.get("active") is False:
            raise ProviderError(ProviderErrorCode.UNAUTHORIZED, "HubSpot token is not active")
        hub_id = data.get("hub_id", data.get("hubId"))
        if hub_id in (None, ""):
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, "HubSpot did not return the account id"
            )
        scopes = data.get("scopes")
        hub_domain = clean_str(data.get("hub_domain", data.get("hubDomain")))
        return AccountInfo(
            external_account_id=str(hub_id),
            name=hub_domain,
            metadata={
                "hub_domain": hub_domain,
                "scopes": sorted(str(s) for s in scopes) if isinstance(scopes, list) else [],
            },
        )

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
                ProviderErrorCode.UNSUPPORTED, f"HubSpot does not sync {object_type}"
            )
        hs_object, modified_property, properties = _OBJECTS[object_type]
        headers = {"Authorization": f"Bearer {access.access_token}"}

        if since is None:  # full sync: list endpoint, cursor paging
            params: dict[str, Any] = {
                "limit": min(page_size, LIST_PAGE_MAX),
                "properties": ",".join(properties),
                "archived": "false",
            }
            if page_token:
                params["after"] = page_token
            response = await self._send(
                "GET",
                f"{self.api_base}/crm/v3/objects/{hs_object}",
                error_mapper=_error,
                headers=headers,
                params=params,
            )
            data = self._json(response, "HubSpot")
            records = self._records(object_type, data, modified_property)
            return RecordPage(
                records=await self._with_links(object_type, records, headers),
                next_page_token=self._next_after(data),
            )

        # Incremental: search for records modified at/after the cursor, oldest first.
        limit = min(page_size, SEARCH_PAGE_MAX)
        body: dict[str, Any] = {
            "filterGroups": [
                {
                    "filters": [
                        {
                            "propertyName": modified_property,
                            "operator": "GTE",
                            "value": str(int(since.timestamp() * 1000)),
                        }
                    ]
                }
            ],
            "sorts": [{"propertyName": modified_property, "direction": "ASCENDING"}],
            "properties": properties,
            "limit": limit,
        }
        if page_token:
            # HubSpot's search guide: "format the value in the after parameter
            # as an integer" (the list endpoint takes it as a query string).
            if not page_token.isdigit():
                raise ProviderError(
                    ProviderErrorCode.INVALID_RESPONSE, "Unexpected HubSpot search paging token"
                )
            body["after"] = int(page_token)
        response = await self._send(
            "POST",
            f"{self.api_base}/crm/v3/objects/{hs_object}/search",
            error_mapper=_error,
            headers=headers,
            json=body,
        )
        data = self._json(response, "HubSpot")
        records = await self._with_links(
            object_type, self._records(object_type, data, modified_property), headers
        )
        after = self._next_after(data)
        if after is not None and (not after.isdigit() or int(after) + limit > SEARCH_RESULT_CAP):
            # Search cannot page past 10,000 results: continue from the newest
            # timestamp instead (records are sorted ascending by it).
            return RecordPage(records=records, next_page_token=None, restart_from_cursor=True)
        return RecordPage(records=records, next_page_token=after)

    async def _with_links(
        self, object_type: SyncObjectType, records: list[ExternalRecord], headers: dict[str, str]
    ) -> list[ExternalRecord]:
        """Add the company and contact of each deal (associations, not properties).

        If a whole request fails, the page fails: nothing of it is stored and
        the job retries it. A deal without a usable answer keeps its link."""
        if object_type is not SyncObjectType.DEAL or not records:
            return records
        ids = {record.external_id for record in records}
        companies, companies_failed = await self._read_links("companies", ids, headers)
        contacts, contacts_failed = await self._read_links("contacts", ids, headers)
        linked: list[ExternalRecord] = []
        for record in records:
            deal_id, fields, unknown = record.external_id, dict(record.fields), []
            for name, links in (("company", companies), ("contact", contacts)):
                if deal_id in links:
                    fields[f"{name}_external_id"] = links[deal_id]
                else:
                    unknown.append(name)
            linked.append(
                dataclasses.replace(
                    record,
                    fields=fields,
                    unknown_links=tuple(unknown),
                    retry_links=deal_id in companies_failed | contacts_failed,
                )
            )
        return linked

    async def _read_links(
        self, to_object: str, deal_ids: set[str], headers: dict[str, str]
    ) -> tuple[dict[str, str | None], set[str]]:
        """Deals without an answer are asked for once more."""
        links: dict[str, str | None] = {}
        failed: set[str] = set()
        for _attempt in range(2):
            missing = deal_ids - links.keys()
            if not missing:
                break
            response = await self._send(
                "POST",
                f"{self.api_base}{ASSOCIATIONS_PATH}/deals/{to_object}/batch/read",
                error_mapper=_error,
                headers=headers,
                json={"inputs": [{"id": deal_id} for deal_id in sorted(missing)]},
            )
            found, errors = _parse_links(self._json(response, "HubSpot"), missing)
            links |= found
            failed |= errors  # still failed if the second answer does not mention it
        return links, failed - links.keys()

    @staticmethod
    def _next_after(data: Mapping[str, Any]) -> str | None:
        paging = data.get("paging")
        if isinstance(paging, dict):
            next_page = paging.get("next")
            if isinstance(next_page, dict) and next_page.get("after") not in (None, ""):
                return str(next_page["after"])
        return None

    def _records(
        self, object_type: SyncObjectType, data: Mapping[str, Any], modified_property: str
    ) -> list[ExternalRecord]:
        results = data.get("results")
        if not isinstance(results, list):
            raise ProviderError(
                ProviderErrorCode.INVALID_RESPONSE, "HubSpot returned no results list"
            )
        records: list[ExternalRecord] = []
        for item in results:
            if not isinstance(item, dict) or item.get("id") in (None, ""):
                raise ProviderError(
                    ProviderErrorCode.INVALID_RESPONSE, "HubSpot returned a record without an id"
                )
            raw_props = item.get("properties")
            props: dict[str, Any] = raw_props if isinstance(raw_props, dict) else {}
            records.append(
                ExternalRecord(
                    object_type=object_type,
                    external_id=str(item["id"]),
                    updated_at=parse_timestamp(
                        props.get(modified_property) or item.get("updatedAt")
                    ),
                    fields=_normalize(object_type, props),
                )
            )
        return records
