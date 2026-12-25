"""In-memory fake HubSpot and Salesforce APIs for tests (httpx.MockTransport).

They implement just enough of each provider's documented behaviour (OAuth
token/introspection/revoke, paging, search/SOQL, error shapes) to exercise the
REAL connector code end to end. Nothing here talks to the internet: every
"live" result in the test suite is a MOCKED provider, not a real CRM.
"""

import base64
import hashlib
import json
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

HUBSPOT_API = "https://api.hubapi.com"
SF_LOGIN = "https://login.salesforce.com"
SF_INSTANCE = "https://acme.my.salesforce.com"
SF_VERSION = "v66.0"


def iso(ts: datetime) -> str:
    return ts.astimezone(UTC).isoformat().replace("+00:00", "Z")


@dataclass
class Failure:
    status: int
    body: Any
    headers: dict[str, str] = field(default_factory=dict)
    times: int = 1


@dataclass
class FakeHubSpot:
    portal_id: str = "12345"
    hub_domain: str = "acme.hubspot.com"
    valid_codes: set[str] = field(default_factory=lambda: {"good-code"})
    access_tokens: set[str] = field(default_factory=set)
    refresh_token: str = "hs-refresh-1"
    refresh_revoked: bool = False
    token_counter: int = 0
    expires_in: int = 1800
    revoked: list[str] = field(default_factory=list)
    objects: dict[str, dict[str, dict[str, Any]]] = field(
        default_factory=lambda: {"companies": {}, "contacts": {}, "deals": {}}
    )
    calls: list[tuple[str, str]] = field(default_factory=list)
    failures: list[tuple[str, Failure]] = field(default_factory=list)  # (path prefix, failure)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    # Properties this portal does not define. HubSpot (documented) omits a
    # requested-but-undefined property and returns a defined-but-empty one as null.
    undefined_properties: set[str] = field(default_factory=set)
    # Deals the associations endpoint reports an error for / says nothing about,
    # and for how many more calls.
    association_errors: dict[str, int] = field(default_factory=dict)
    association_silence: dict[str, int] = field(default_factory=dict)

    # --- data helpers --------------------------------------------------------------
    def put(self, kind: str, record_id: str, modified: datetime, **props: Any) -> None:
        modified_key = "lastmodifieddate" if kind == "contacts" else "hs_lastmodifieddate"
        self.objects[kind][record_id] = {**props, modified_key: iso(modified)}

    def fail(
        self, path_prefix: str, status: int, body: Any = None, *, times: int = 1, **headers: str
    ) -> None:
        self.failures.append((path_prefix, Failure(status, body or {}, headers, times)))

    def _new_access(self) -> str:
        self.token_counter += 1
        token = f"hs-access-{self.token_counter}"
        self.access_tokens.add(token)
        return token

    # --- transport -----------------------------------------------------------------
    def handler(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        path = url.path
        self.calls.append((request.method, path))
        for index, (prefix, failure) in enumerate(self.failures):
            if path.startswith(prefix):
                failure.times -= 1
                if failure.times <= 0:
                    self.failures.pop(index)
                return httpx.Response(failure.status, json=failure.body, headers=failure.headers)

        if path == "/oauth/2026-09/token":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.token_requests.append(form)
            if form.get("client_secret") != "hs-secret":
                return httpx.Response(
                    400, json={"status": "BAD_CLIENT_ID", "category": "BAD_CLIENT_ID"}
                )
            if form["grant_type"] == "authorization_code":
                if form.get("code") not in self.valid_codes:
                    return httpx.Response(
                        400, json={"status": "BAD_AUTH_CODE", "category": "BAD_AUTH_CODE"}
                    )
                self.valid_codes.discard(form["code"])
            elif form["grant_type"] == "refresh_token":
                if self.refresh_revoked or form.get("refresh_token") != self.refresh_token:
                    return httpx.Response(
                        400, json={"status": "BAD_REFRESH_TOKEN", "category": "BAD_REFRESH_TOKEN"}
                    )
            return httpx.Response(
                200,
                json={
                    "token_type": "bearer",
                    "access_token": self._new_access(),
                    "refresh_token": self.refresh_token,
                    "expires_in": self.expires_in,
                },
            )
        if path == "/oauth/2026-09/token/introspect":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if form.get("token") not in self.access_tokens:
                return httpx.Response(200, json={"active": False})
            return httpx.Response(
                200,
                json={
                    "active": True,
                    "hub_id": int(self.portal_id),
                    "hub_domain": self.hub_domain,
                    "scopes": ["oauth", "crm.objects.companies.read"],
                    "token_use": "access_token",
                },
            )
        if path == "/oauth/2026-09/token/revoke":
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            self.revoked.append(form.get("token", ""))
            self.refresh_revoked = True
            return httpx.Response(200, json={})

        auth = request.headers.get("authorization", "")
        if not auth.startswith("Bearer ") or auth[7:] not in self.access_tokens:
            return httpx.Response(
                401, json={"status": "error", "category": "EXPIRED_AUTHENTICATION"}
            )
        parts = path.strip("/").split("/")
        if parts[:4] == ["crm", "associations", "2026-09", "deals"] and len(parts) == 7:
            return self._associations(parts[4], json.loads(request.content)["inputs"])
        if parts[:3] == ["crm", "v3", "objects"] and len(parts) >= 4:
            kind = parts[3]
            records = self.objects.get(kind, {})
            modified_key = "lastmodifieddate" if kind == "contacts" else "hs_lastmodifieddate"
            if request.method == "GET" and len(parts) == 4:
                params = dict(request.url.params)
                limit = int(params.get("limit", "10"))
                start = int(params.get("after", "0"))
                ids = sorted(records)
                requested = [p for p in params.get("properties", "").split(",") if p]
                return self._page(ids, records, start, limit, modified_key, requested or None)
            if request.method == "POST" and len(parts) == 5 and parts[4] == "search":
                body = json.loads(request.content)
                if "after" in body and not isinstance(body["after"], int):
                    # Documented: the search `after` must be an integer.
                    return httpx.Response(400, json={"category": "VALIDATION_ERROR"})
                limits = {
                    f["operator"]: int(f["value"]) for f in body["filterGroups"][0]["filters"]
                }
                assert limits.keys() <= {"GTE", "LTE"}
                matching = [
                    rid
                    for rid in records
                    if limits["GTE"]
                    <= int(_parse(records[rid][modified_key]).timestamp() * 1000)
                    <= limits.get("LTE", 10**15)
                ]
                matching.sort(key=lambda rid: (records[rid][modified_key], rid))
                return self._page(
                    matching,
                    records,
                    int(body.get("after", 0)),
                    int(body["limit"]),
                    modified_key,
                    body.get("properties"),
                )
        return httpx.Response(404, json={"status": "error", "category": "OBJECT_NOT_FOUND"})

    def _associations(self, kind: str, inputs: list[dict[str, str]]) -> httpx.Response:
        """Batch read of a deal's ``_company`` / ``_contact`` (one id or a list;
        ``_primary`` names the primary company).

        The shape of ``results`` follows HubSpot's associations guide. The
        ``errors`` of a 207 answer are NOT described there: they are modelled on
        what developers report, and need checking against a real portal."""
        noun = "company" if kind == "companies" else "contact"
        results: list[dict[str, Any]] = []
        errors: list[dict[str, Any]] = []
        for deal_id in (item["id"] for item in inputs):
            if self.association_silence.get(deal_id, 0) > 0:
                self.association_silence[deal_id] -= 1
                continue
            error = {"status": "error", "context": {"fromObjectId": [deal_id]}}
            if self.association_errors.get(deal_id, 0) > 0:
                self.association_errors[deal_id] -= 1
                errors.append(error | {"category": "INTERNAL_ERROR"})
                continue
            deal = self.objects["deals"].get(deal_id, {})
            stored = deal.get(f"_{noun}")
            linked = stored if isinstance(stored, list) else [stored] if stored else []
            if not linked:
                sub_category = "crm.associations.NO_ASSOCIATIONS_FOUND"
                errors.append(error | {"category": "OBJECT_NOT_FOUND", "subCategory": sub_category})
                continue
            to = []
            for record_id in linked:
                types = [{"category": "HUBSPOT_DEFINED", "typeId": 341, "label": None}]
                if noun == "company" and record_id == deal.get("_primary"):
                    types.append({"category": "HUBSPOT_DEFINED", "typeId": 5, "label": "Primary"})
                to.append({"toObjectId": record_id, "associationTypes": types})
            results.append({"from": {"id": deal_id}, "to": to})
        body: dict[str, Any] = {"status": "COMPLETE", "results": results}
        if errors:
            body |= {"numErrors": len(errors), "errors": errors}
        return httpx.Response(207 if errors else 200, json=body)

    def _page(
        self,
        ids: list[str],
        records: dict[str, dict[str, Any]],
        start: int,
        limit: int,
        modified_key: str,
        requested: list[str] | None = None,
    ) -> httpx.Response:
        chunk = ids[start : start + limit]

        def item(rid: str) -> dict[str, Any]:
            stored = {k: v for k, v in records[rid].items() if not k.startswith("_")}
            if requested is None:
                props = stored
            else:
                props = {
                    name: stored.get(name)
                    for name in requested
                    if name not in self.undefined_properties
                }
            return {"id": rid, "properties": props, "updatedAt": stored[modified_key]}

        body: dict[str, Any] = {"total": len(ids), "results": [item(rid) for rid in chunk]}
        if start + limit < len(ids):
            body["paging"] = {"next": {"after": str(start + limit)}}
        return httpx.Response(200, json=body)


@dataclass
class FakeSalesforce:
    org_id: str = "00D000000000001EAA"
    org_name: str = "Acme Inc"
    valid_codes: set[str] = field(default_factory=lambda: {"sf-code"})
    access_tokens: set[str] = field(default_factory=set)
    refresh_token: str = "sf-refresh-1"
    counter: int = 0
    page_size: int = 2
    instance_url: str = SF_INSTANCE
    rows: dict[str, list[dict[str, Any]]] = field(
        default_factory=lambda: {"Account": [], "Contact": [], "Lead": [], "Opportunity": []}
    )
    challenges: list[str] = field(default_factory=list)
    token_requests: list[dict[str, str]] = field(default_factory=list)
    queries: list[str] = field(default_factory=list)
    cursors: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    failures: list[tuple[str, Failure]] = field(default_factory=list)
    # Multi-currency orgs have Opportunity.CurrencyIsoCode; querying it in any
    # other org fails the whole SOQL query (INVALID_FIELD).
    multi_currency: bool = False
    describe_calls: int = 0

    def fail(self, path_prefix: str, status: int, body: Any, *, times: int = 1) -> None:
        self.failures.append((path_prefix, Failure(status, body, {}, times)))

    def handler(self, request: httpx.Request) -> httpx.Response:
        url = urlsplit(str(request.url))
        path = url.path
        for index, (prefix, failure) in enumerate(self.failures):
            if path.startswith(prefix):
                failure.times -= 1
                if failure.times <= 0:
                    self.failures.pop(index)
                return httpx.Response(failure.status, json=failure.body)
        if f"{url.scheme}://{url.netloc}" == SF_LOGIN:
            form = {k: v[0] for k, v in parse_qs(request.content.decode()).items()}
            if path == "/services/oauth2/token":
                self.token_requests.append(form)
                if form["grant_type"] == "authorization_code":
                    if form.get("code") not in self.valid_codes:
                        return httpx.Response(400, json={"error": "invalid_grant"})
                    verifier = form.get("code_verifier", "")
                    challenge = (
                        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest())
                        .decode()
                        .rstrip("=")
                    )
                    if challenge not in self.challenges:
                        return httpx.Response(400, json={"error": "invalid_grant"})
                    self.valid_codes.discard(form["code"])
                elif form.get("refresh_token") != self.refresh_token:
                    return httpx.Response(400, json={"error": "invalid_grant"})
                self.counter += 1
                token = f"sf-access-{self.counter}"
                self.access_tokens.add(token)
                body = {
                    "access_token": token,
                    "instance_url": self.instance_url,
                    "id": f"{SF_LOGIN}/id/{self.org_id}/005000000000001",
                    "token_type": "Bearer",
                    "issued_at": "1764300000000",
                }
                if form["grant_type"] == "authorization_code":
                    body["refresh_token"] = self.refresh_token
                return httpx.Response(200, json=body)
            if path == "/services/oauth2/revoke":
                return httpx.Response(200)
        auth = request.headers.get("authorization", "")
        if auth[7:] not in self.access_tokens:
            return httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID", "message": "x"}])
        if path == f"/services/data/{SF_VERSION}/sobjects/Opportunity/describe":
            self.describe_calls += 1
            names = ["Id", "Name", "Amount", "StageName", "CloseDate", "Probability"]
            names += ["IsClosed", "IsWon", "AccountId", "SystemModstamp", "CreatedDate"]
            if self.multi_currency:
                names.append("CurrencyIsoCode")
            return httpx.Response(
                200, json={"name": "Opportunity", "fields": [{"name": n} for n in names]}
            )
        if path == f"/services/data/{SF_VERSION}/query":
            soql = dict(request.url.params)["q"]
            self.queries.append(soql)
            if "CurrencyIsoCode" in soql and not self.multi_currency:
                return httpx.Response(
                    400, json=[{"errorCode": "INVALID_FIELD", "message": "No such column"}]
                )
            if "FROM Organization" in soql:
                return httpx.Response(
                    200,
                    json={"done": True, "records": [{"Id": self.org_id, "Name": self.org_name}]},
                )
            sobject = soql.split(" FROM ")[1].split(" ")[0]
            selected = [f.strip() for f in soql[len("SELECT ") :].split(" FROM ")[0].split(",")]
            # Salesforce returns exactly the selected fields (null when empty).
            rows = [{f: row.get(f) for f in selected} | _hidden(row) for row in self.rows[sobject]]
            if sobject == "Lead":
                rows = [r for r in rows if not r.get("IsConverted")]
            if "SystemModstamp >= " in soql:
                since = _parse(soql.split("SystemModstamp >= ")[1].split(" ")[0])
                rows = [r for r in rows if _parse(r["SystemModstamp"]) >= since]
            return self._batch(rows)
        if path.startswith(f"/services/data/{SF_VERSION}/query/"):
            locator = path.rsplit("/", 1)[1]
            return self._batch(self.cursors.pop(locator))
        return httpx.Response(404, json=[{"errorCode": "NOT_FOUND"}])

    def _batch(self, rows: list[dict[str, Any]]) -> httpx.Response:
        head, rest = rows[: self.page_size], rows[self.page_size :]
        body: dict[str, Any] = {"totalSize": len(rows), "done": not rest, "records": head}
        if rest:
            locator = f"01g{len(self.cursors)}-{len(rest)}"
            self.cursors[locator] = rest
            body["nextRecordsUrl"] = f"/services/data/{SF_VERSION}/query/{locator}"
        return httpx.Response(200, json=body)


class FakeCRM:
    """Routes requests to the right fake by host."""

    def __init__(self) -> None:
        self.hubspot = FakeHubSpot()
        self.salesforce = FakeSalesforce()

    def handler(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        if host == "api.hubapi.com":
            return self.hubspot.handler(request)
        if host.endswith("salesforce.com"):
            return self.salesforce.handler(request)
        return httpx.Response(599, json={"error": "unexpected host in test"})

    def client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(
            transport=httpx.MockTransport(self.handler), follow_redirects=False
        )


def salesforce_outbound_message(
    org_id: str,
    notifications: list[tuple[str, str, str, dict[str, str]]],
    *,
    session_id: str | None = None,
) -> bytes:
    """A synthetic Outbound Message (SOAP 1.1), shaped like the ones a
    Salesforce Flow / workflow rule sends. ``notifications``: (notification
    id, sObject type, record id, extra fields)."""
    items = []
    for notification_id, sobject_type, record_id, fields in notifications:
        extra = "".join(f"<sf:{k}>{v}</sf:{k}>" for k, v in fields.items())
        items.append(
            "<Notification>"
            f"<Id>{notification_id}</Id>"
            f'<sObject xsi:type="sf:{sobject_type}" '
            'xmlns:sf="urn:sobject.enterprise.soap.sforce.com">'
            f"<sf:Id>{record_id}</sf:Id>{extra}"
            "</sObject></Notification>"
        )
    session = (
        f"<SessionId>{session_id}</SessionId>" if session_id else '<SessionId xsi:nil="true"/>'
    )
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<soapenv:Envelope xmlns:soapenv="http://schemas.xmlsoap.org/soap/envelope/" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance">'
        "<soapenv:Body>"
        '<notifications xmlns="http://soap.sforce.com/2005/09/outbound">'
        f"<OrganizationId>{org_id}</OrganizationId>"
        "<ActionId>04k000000000001AAA</ActionId>"
        f"{session}"
        f"<EnterpriseUrl>{SF_INSTANCE}/services/Soap/c/66.0/00D000000000001</EnterpriseUrl>"
        f"<PartnerUrl>{SF_INSTANCE}/services/Soap/u/66.0/00D000000000001</PartnerUrl>"
        + "".join(items)
        + "</notifications></soapenv:Body></soapenv:Envelope>"
    ).encode("utf-8")


def _hidden(row: dict[str, Any]) -> dict[str, Any]:
    # Fields the fake filters on but a real response would not include.
    return {k: row[k] for k in ("IsConverted",) if k in row}


def _parse(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00").replace("+0000", "+00:00"))


def sf_stamp(ts: datetime) -> str:
    return ts.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.000+0000")
