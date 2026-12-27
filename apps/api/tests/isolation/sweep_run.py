"""The sweep itself: B calls every route with A's ids and with random ones (E19-S01, TEN-010)."""
# ruff: noqa: E501 -- SQL and one-line assertions read better unwrapped

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
from fastapi import FastAPI

from tests.isolation.sweep_engine import (
    ID_FAMILY,
    NOT_A_RECORD,
    REFERENCE_FAMILY,
    ROUTE_FIELD_FAMILY,
    SELECTORS,
    UNSEEDED_FAMILIES,
    UNTYPED,
    Builder,
    Route,
    carries,
    decode,
    fill,
    leaks,
    numbers,
    openapi_operation,
    parse_json,
    path_values,
    readable,
    resolve,
    route_table,
    same_problem,
    untyped_fields,
    uuid_fields,
    uuid_kind,
    variants,
)
from tests.isolation.sweep_world import World, write_headers

# Routes B must not be able to use on A's data, but that have no tenant record to select.
# key "METHOD path" -> one-line reason.
EXEMPT: dict[str, str] = {
    **{
        f"POST /api/v1/auth/{name}": "pre-tenant or own-session authentication; selects no tenant record"
        for name in (
            "login",
            "logout",
            "mfa/confirm",
            "mfa/enroll",
            "mfa/verify",
            "organization",
            "reset",
            "reset-request",
        )
    },
    "POST /api/v1/auth/google/start": "pre-tenant, or the caller's own link; selects no tenant record",
    "GET /api/v1/auth/google/callback": "the state and the browser cookie are the credential; off (404) here",
    "POST /api/v1/auth/google/disconnect": "acts on the caller's own identity",
    "DELETE /api/v1/auth/mfa": "acts on the caller's own identity",
    "DELETE /api/v1/auth/sessions": "revokes the caller's own sessions",
    "PATCH /api/v1/auth/me": "edits the caller's own profile",
    "POST /api/v1/signup": "public, pre-tenant (E18-S02)",
    "POST /api/v1/signup/resend": "public, pre-tenant (E18-S02)",
    "POST /api/v1/signup/verify": "public, pre-tenant (E18-S02)",
    "GET /api/v1/signup/google": "public, pre-tenant: the browser's own attempt (E30-S09)",
    "POST /api/v1/signup/google": "public, pre-tenant: creates a new tenant (E30-S09)",
    "POST /api/v1/invitations/accept": "public: the invitation token is the credential",
    **{
        f"POST /api/v1/oauth/{name}": "public: the code or token sent is the credential (E30-S14)"
        for name in ("token", "revoke")
    },
    **{
        f"POST /api/v1/oauth/{name}": "a query about an outside client; it writes for the caller's "
        "own session and names no record (E30-S14)"
        for name in ("request", "consent")
    },
    "POST /api/v1/mcp": "the bearer token is the credential, no session; another organization's ids "
    "sent to every tool: test_mcp.py::test_another_organizations_records_are_not_there (E30-S15)",
    "POST /api/v1/webhooks/email": "provider webhook: signature is the credential, no session",
    **{
        f"POST /internal/jobs/{name}": "cron route behind the origin and job secrets, no session"
        for name in (
            "approval-reminders",
            "budget-reconcile",
            "business-monitors",
            "email-domain-check",
            "fx-ingest",
            "notification-digest",
            "requisition-expiry",
            "tick",
            "trials",
            "vendor-document-expiry",
        )
    },
}

# Writes with no reference to another record: B creates or changes only its own data.
NO_REFERENCE_WRITES: frozenset[str] = frozenset(
    {
        "POST /api/v1/admin/sending-domain/check",
        "POST /api/v1/admin/vendor-questionnaires",
        "POST /api/v1/budget/pool/funding",
        "POST /api/v1/feedback",
        "POST /api/v1/fiscal/years/{fiscal_year}:generate",
        "POST /api/v1/imports",
        "POST /api/v1/master/{kind}",
        "POST /api/v1/notifications/read-all",
        "POST /api/v1/organization/export",
        "POST /api/v1/vendors/duplicate-check",
        "PUT /api/v1/fiscal/calendar",
        "PUT /api/v1/me/grid-preferences/{grid_id}",
        "PUT /api/v1/me/notification-preferences/{event}",
        "PUT /api/v1/org/base-currency",
        "PUT /api/v1/org/tenant-label",
        "PUT /api/v1/organization/ai-assistants",
    }
)

# valid-body fields a schema cannot generate; merged over the generated body
_LINE = {
    "line_type": "item",
    "description": "B line",
    "quantity": "1.0000",
    "uom_code": "EA",
    "unit_price": "1.0000",
}

BODY_OVERRIDES: dict[str, dict[str, Any]] = {
    "POST /api/v1/vendors/{id}/contacts": {"type": "billing"},
    "POST /api/v1/vendors/{id}/documents": {"type_code": "ZZD"},
    "PUT /api/v1/requisitions/{id}/lines": {"$line": _LINE},
    "PUT /api/v1/requisitions/{id}/lines/{line_id}": _LINE,
    "POST /api/v1/feedback": {"route": "/dashboard"},
    # the tag sweep runs on a requisition, so B's own group must apply to one
    "POST /api/v1/label-groups": {"document_types": ["requisition"]},
    # the identifier one of A's vendors holds (seed_extra): B must get no match for it
    "POST /api/v1/vendors/duplicate-check": {"identifiers": {"ZZD": "ZZADUP1"}},
    "POST /api/v1/vendors/{id}/scores/{sid}/disputes/{did}/resolve": {
        "resolution": "dismissed",
        "note": "Sweep",
    },
    "PUT /api/v1/reporting/shared-views/{id}": {
        "period": "range",
        "from_date": "2026-01-01",
        "to_date": "2026-12-31",
        "project_id": None,  # a unit or a project, and tag filters only on a unit
        "tag_ids": [],
        "no_value_ids": [],
    },
    "POST /api/v1/custom-fields/{id}/rule": {"expression": {"calc": {"const": "1"}}},
    "POST /api/v1/approvals/delegations": {
        "starts_at": "2026-03-15T10:00:00Z",
        "ends_at": "2026-04-15T10:00:00Z",
    },
}

# query values a schema cannot generate; route key -> params
QUERY_OVERRIDES: dict[str, dict[str, Any]] = {
    "GET /api/v1/approvals/eligible-approvers": {"scope_type": "bu"},
}

# body values that make the request valid when exactly this reference field is the one under test
FIELD_OVERRIDES: dict[tuple[str, str | None], dict[str, Any]] = {
    # B's own parent records (seed_own_parents): nothing of A's, so every field is valid
    ("POST /api/v1/projects/{id}/risks", ""): {
        "likelihood": 2,
        "impact": 3,
        "owner_id": "$own:identity",
    },
    ("POST /api/v1/projects/{id}/risks", "owner_id"): {"likelihood": 2, "impact": 3},
    ("POST /api/v1/sourcing/rfqs/{id}/invitees", "contact_ids"): {
        "vendor_id": "$own:vendor_active"
    },
    **{
        ("POST /api/v1/warehouses/{id}/stock/assignments", name): {"project_id": "$own:project"}
        for name in ("item_id", "from_location_id", "origin_receipt_id")
    },
    **{
        ("POST /api/v1/warehouses/{id}/stock/transfers", name): {
            "to_warehouse_id": "$own:warehouse_to"
        }
        for name in ("item_id", "from_location_id", "to_location_id")
    },
    ("POST /api/v1/projects", ""): {
        "department_code": "$own:department_code",
        "ledger_account_code": "$own:ledger_account_code",
    },
    ("POST /api/v1/vendors", ""): {"availability": "global"},
    ("POST /api/v1/requisitions", ""): {
        "bu_id": "$own:org_unit",
        "sponsor_ids": ["$own:identity"],
    },
    ("POST /api/v1/invitations", "scope_id"): {"scope_type": "bu"},
    ("POST /api/v1/workflows", "scope_id"): {"scope_type": "bu"},
    ("POST /api/v1/vendors", "unit_ids"): {"availability": "restricted"},
    ("POST /api/v1/requisitions", "delivery_address_id"): {
        "bu_id": "$own:org_unit",
        "sponsor_ids": ["$own:identity"],
    },
    ("POST /api/v1/requisitions", "sponsor_ids"): {"bu_id": "$own:org_unit"},
    ("POST /api/v1/custom-fields", "propagate_from"): {"document_type": "requisition"},
    ("POST /api/v1/vendors/onboarding-requests", "unit_ids"): {"availability": "restricted"},
    ("POST /api/v1/vendors/{id}/changes", "unit_ids"): {"payload": {"availability": "restricted"}},
    **{
        ("POST /api/v1/projects", name): {
            "department_code": "$own:department_code",
            "ledger_account_code": "$own:ledger_account_code",
        }
        for name in ("owner_id", "sponsor_id", "sponsor_ids")
    },
}

# a graph needs an end node beside the generated one
for _key in (
    "POST /api/v1/workflows/{id}/versions",
    "PUT /api/v1/workflows/{id}/versions/{version}",
):
    FIELD_OVERRIDES[(_key, "user_ids")] = {"$nodes": [{"id": "end", "kind": "end"}]}

# a dict-keyed id is refused under the dict's key, so the app's problem code names the lookup
LOOKUP_PROBLEM: dict[str, str] = {"groups": "unknown_group", "groups{}": "unknown_tag"}

# reporting filters answer one identical 422 for a dimension B cannot see, A's or random
REPORTING_DIMENSIONS = ("group_id", "tag", "no_value", "tag_ids", "no_value_ids")

# multipart text fields a schema cannot generate
FORM_FIELDS: dict[str, dict[str, str]] = {
    "POST /api/v1/projects/{project_id}/budget/actuals": {
        "payload": json.dumps(
            {
                "amount": "5.0000",
                "currency": "USD",
                "effective_date": "2026-03-15",
                "reason": "Sweep",
            }
        )
    },
    "POST /api/v1/imports": {"template": "projects"},
}


def own(world: World, value: Any) -> Any:
    """Swap a '$own:<family>' placeholder for the record B itself owns."""
    if isinstance(value, list):
        return [own(world, item) for item in value]
    return world.own[value[5:]] if isinstance(value, str) and value.startswith("$own:") else value


def names_field(response: httpx.Response, field: str) -> bool:
    """A 422 whose error list points at the id field itself: the app's 'no such record' for a body id."""
    errors = (parse_json(response) or {}).get("errors", []) if response.status_code == 422 else []
    # "lines/0/catalogue_item_id" points at catalogue_item_id as much as the bare name does
    return any(e.get("field", "").rsplit("/", 1)[-1].split("[")[0] == field for e in errors)


# If-Match is quoted by default; these read a bare integer
IF_MATCH: dict[str, str] = {
    "PATCH /api/v1/projects/{id}": "1",
    "PATCH /api/v1/projects/{id}/risks/{risk_id}": "1",
    "PUT /api/v1/workflows/{id}/versions/{version}": "1",
}

# a stale version answers before any lookup: path prefix -> the current one
CURRENT_VERSION: dict[str, str] = {
    "/api/v1/warehouses/{id}": "SELECT row_version FROM warehouse WHERE id=%s",
    "/api/v1/requisitions/{id}": "SELECT version FROM requisition WHERE id=%s",
    "/api/v1/sourcing/rfqs/{id}": "SELECT edit_revision FROM rfq WHERE id=%s",
    "/api/v1/reporting/shared-views/{id}": "SELECT version FROM shared_view WHERE id=%s",
}


def query_params(
    spec: dict[str, Any], operation: dict[str, Any], builder: Builder
) -> dict[str, Any]:
    found: dict[str, Any] = {}
    for parameter in operation.get("parameters", []):
        if parameter["in"] != "query":
            continue
        name = parameter["name"]
        schema = parameter.get("schema", {})
        reference = name in REFERENCE_FAMILY and uuid_kind(spec, schema)
        if parameter.get("required") or (reference and builder.only in (None, name)):
            found[name] = builder.value(schema, name)
    found.update(QUERY_OVERRIDES.get(builder.route_key, {}))
    return found


async def call(
    client: httpx.AsyncClient,
    app: FastAPI,
    world: World,
    route: Route,
    values: dict[str, str | int],
    *,
    foreign: bool,
    only: str | None = None,
    missing: set[str] | None = None,
) -> httpx.Response:
    spec = app.openapi()
    operation = openapi_operation(app, route)
    builder = Builder(spec, world, foreign=foreign, only=only, route_key=route.key)
    kwargs: dict[str, Any] = {"params": query_params(spec, operation, builder)}
    headers: dict[str, str] = {}
    if route.method != "GET":
        match = IF_MATCH.get(route.key, '"1"')
        for prefix, sql in CURRENT_VERSION.items():
            if route.path.startswith(prefix):
                row = world.conn.execute(sql, (str(values["id"]),)).fetchone()
                match = str(row[0]) if row else match
        headers = write_headers(client, **{"If-Match": match})
        content = operation.get("requestBody", {}).get("content", {})
        if "application/json" in content:
            kwargs["json"] = builder.value(
                resolve(spec, content["application/json"]["schema"]), "body"
            )
            # an override never replaces the field under test
            extra = BODY_OVERRIDES.get(route.key, {}) | FIELD_OVERRIDES.get((route.key, only), {})
            line = extra.get("$line", {})
            for key, value in extra.items():
                if key in (only, "$line", "$nodes"):
                    continue
                built = kwargs["json"].get(key)
                inside = only and isinstance(built, dict) and carries(built, only)
                kwargs["json"][key] = built | value if inside else own(world, value)
            if "$nodes" in extra:
                kwargs["json"]["graph"]["nodes"] += extra["$nodes"]
            if line:
                kwargs["json"]["lines"] = [x | line for x in kwargs["json"].get("lines") or [{}]]
        elif "multipart/form-data" in content:
            schema = resolve(spec, content["multipart/form-data"]["schema"])
            fields = {
                name: builder.value(sub, name)
                for name, sub in schema.get("properties", {}).items()
                if sub.get("format") != "binary"
            }
            fields.update(FORM_FIELDS.get(route.key, {}))
            kwargs["data"] = {k: v for k, v in fields.items() if isinstance(v, str)}
            kwargs["files"] = {"file": ("sweep.csv", b"a,b\n1,2\n", "text/csv")}
    if missing is not None:
        missing |= builder.missing
    response = await client.request(
        route.method, fill(route.path, values), headers=headers, **kwargs
    )
    parts = [kwargs.get(part) for part in ("params", "json", "data")]
    response.extensions["field_sent"] = bool(only) and carries(parts, only or "")
    return response


def brief(response: httpx.Response) -> str:
    document = parse_json(response)
    if isinstance(document, dict):
        document = {k: v for k, v in document.items() if k not in ("type", "title", "instance")}
    return json.dumps(document)[:420]


def judge(label: str, response: httpx.Response, world: World) -> list[str]:
    problems = []
    if response.status_code != 404:
        problems.append(f"{label}: expected 404, got {response.status_code}: {response.text[:200]}")
    for leak in leaks(readable(response), world):
        problems.append(f"{label}: response leaks A's {leak}")
    return problems


def field_failures(
    route: Route,
    name: str,
    hit: httpx.Response,
    miss: httpx.Response,
    world: World,
    label: str,
    *,
    unreached: dict[tuple[str, str], str] | None = None,
) -> list[str]:
    """One reference field: A's id and a random one answer alike, nothing of A's, and the lookup ran."""
    failures = []
    if not (hit.extensions["field_sent"] and miss.extensions["field_sent"]):
        return [f"{label}: the request never carried the field, so nothing was tested"]
    for text, response in (("A's id", hit), ("a random id", miss)):
        failures += [
            f"{label} ({text}): response leaks A's {leak}"
            for leak in leaks(readable(response), world)
        ]
    listed = (
        names_field(hit, name)
        and names_field(miss, name)
        or "/reporting/" in route.path
        and name in REPORTING_DIMENSIONS
        and hit.status_code == miss.status_code == 422
        and all("reporting dimension you can see" in r.text for r in (hit, miss))
        or name in LOOKUP_PROBLEM
        and hit.status_code == miss.status_code == 422
        and all(f'"{LOOKUP_PROBLEM[name]}"' in r.text for r in (hit, miss))
    )
    if unreached is not None and (route.key, name) in unreached:
        if not field_failures(route, name, hit, miss, world, label):
            failures.append(f"{label}: listed as unreached but its lookup runs; drop the entry")
        return failures  # no lookup ran, so there is no answer to compare; leaks are still checked
    if route.method == "GET":
        ok = hit.status_code in (200, 404) and miss.status_code in (200, 404)
    else:
        ok = hit.status_code == 404 and miss.status_code == 404
    if not ok and not listed:
        failures.append(
            f"{label}: A's id answers {hit.status_code}, a random one "
            f"{miss.status_code}: {brief(hit)}"
        )
    if not same_problem(hit, miss):
        failures.append(
            f"{label}: A's id answers {hit.status_code}, a random one "
            f"{miss.status_code}, or the bodies differ"
        )
    return failures


async def sweep_routes(
    app: FastAPI,
    world: World,
    b: httpx.AsyncClient,
    routes: list[Route],
    *,
    families: dict[str, str] | None = None,
) -> list[str]:
    """B against every route in `routes`; returns one line per failure, naming the route."""
    spec = app.openapi()
    failures: list[str] = []
    if families:
        ID_FAMILY.update(families)
    try:
        gate = asyncio.Semaphore(12)

        async def one(route: Route) -> None:
            async with gate:
                for document in variants(route):
                    await check(route, document)

        async def check(route: Route, document: str | None) -> None:
            if route.key in EXEMPT:
                return
            tag = route.key if document is None else f"{route.key} <{document}>"
            operation = openapi_operation(app, route)
            foreign = path_values(route, world, foreign=True, document=document)
            if isinstance(foreign, str):
                failures.append(f"{tag}: {foreign}")
                return
            control = path_values(route, world, foreign=False, document=document)
            assert not isinstance(control, str)
            fields = sorted({name for _, name in uuid_fields(spec, operation)})
            for name in fields:
                if name not in NOT_A_RECORD and not (
                    (route.key, name) in ROUTE_FIELD_FAMILY or name in REFERENCE_FAMILY
                ):
                    failures.append(f"{tag}: uuid field {name!r} is in no family map")
            for name in sorted(untyped_fields(spec, operation) - set(UNTYPED)):
                failures.append(f"{tag}: field {name!r} is untyped and nobody says what it holds")
            fields = [n for n in fields if n not in NOT_A_RECORD]
            has_ids = any(name not in SELECTORS for name in route.params)
            if has_ids:  # the path id on its own: no optional reference, B's own in required ones
                hit = await call(b, app, world, route, foreign, foreign=True, only="")
                miss = await call(b, app, world, route, control, foreign=False, only="")
                failures.extend(judge(f"{tag} (A's id)", hit, world))
                failures.extend(judge(f"{tag} (random id)", miss, world))
                if not same_problem(hit, miss):
                    failures.append(
                        f"{tag}: A's id answers {hit.status_code}, a random one "
                        f"{miss.status_code}, or the bodies differ"
                    )
                return
            if not fields:
                if route.method != "GET" and route.key not in NO_REFERENCE_WRITES:
                    failures.append(f"{tag}: write with no reference to a record is not listed")
                    return
                response = await call(b, app, world, route, foreign, foreign=True)
                if route.method != "GET" and response.status_code >= 300:
                    failures.append(f"{tag}: B's own write answers {brief(response)}")
                failures.extend(
                    f"{tag}: response leaks A's {x}" for x in leaks(readable(response), world)
                )
                return
            if route.method == "GET":  # the list itself, before any filter narrows it
                bare = await call(b, app, world, route, foreign, foreign=True, only="")
                failures.extend(
                    f"{tag} (no filter): response leaks A's {x}"
                    for x in leaks(readable(bare), world)
                )
            for name in fields:
                gone: set[str] = set()
                hit = await call(
                    b, app, world, route, foreign, foreign=True, only=name, missing=gone
                )
                miss = await call(b, app, world, route, control, foreign=False, only=name)
                label = f"{tag} [{name}]"
                for family in sorted(gone - set(UNSEEDED_FAMILIES)):
                    failures.append(f"{label}: A has no {family} row to send")
                failures.extend(field_failures(route, name, hit, miss, world, label))

        # the calendar locks once a fiscal year exists, so it goes before fiscal/years:generate
        first = [r for r in routes if r.key == "PUT /api/v1/fiscal/calendar"]
        await asyncio.gather(*(one(r) for r in first))
        await asyncio.gather(*(one(r) for r in routes if r not in first))
    finally:
        for key in families or {}:
            ID_FAMILY.pop(key, None)
    return failures


# B's own parent records, created through the API: family -> POST route. Order matters: a child
# needs its parent in world.own.
OWN_PARENTS: dict[str, str] = {
    "project": "POST /api/v1/projects",
    "vendor": "POST /api/v1/vendors",
    "warehouse": "POST /api/v1/warehouses",
    "requisition": "POST /api/v1/requisitions",
    "warehouse_location": "POST /api/v1/warehouses/{id}/locations",
    "project_phase": "POST /api/v1/projects/{id}/phases",
    "project_milestone": "POST /api/v1/projects/{id}/milestones",
    "project_risk": "POST /api/v1/projects/{id}/risks",
    "vendor_contact": "POST /api/v1/vendors/{id}/contacts",
    "label_group": "POST /api/v1/label-groups",
    "custom_field_definition": "POST /api/v1/custom-fields",
    "shared_view": "POST /api/v1/reporting/shared-views",
    "note": "POST /api/v1/documents/{document_type}/{document_id}/notes",
    "workflow_definition": "POST /api/v1/workflows",
}

_NO_ASSET = "B has no asset: one only comes from a received purchase order"
_NO_PO = "B has no purchase order: it needs an award or an approved requisition"
_NO_BID = "B has no bid: it needs a published RFQ, which needs an approved requisition line"
_NO_TASK = "B has no approval task: it needs a running approval workflow"
_NO_AMENDMENT = "B has no amendment: it needs an approved requisition"
_DRAFT_RFQ = "B's RFQ cannot be published (no approved requisition line): 409 before the lookup"
_NO_STOCK = "B holds no stock (it only comes from a goods receipt): 409 before the lookup"
_DRAFT_GRAPH = (
    "a draft graph stores approver ids unread; validation and publish look them up inside the "
    "workflow's own organization (tests/approvals/test_eligibility.py)"
)
_EVALUATOR = "403: only the RFQ's evaluators may score, and B's draft RFQ has none"

# (route key, field) whose lookup B's own records cannot reach: reason. An entry that does reach
# it fails the sweep.
NESTED_UNREACHED: dict[tuple[str, str], str] = {
    (route, name): reason
    for route, names, reason in (
        ("PATCH /api/v1/assets/{id}", "custodian_id location_id project_id", _NO_ASSET),
        ("PATCH /api/v1/purchase-orders/{id}", "ship_to_address_id", _NO_PO),
        ("PATCH /api/v1/purchase-orders/{id}/changes/{number}", "project_id rfq_line_id", _NO_PO),
        ("POST /api/v1/purchase-orders/{id}/reduce", "project_id", _NO_PO),
        ("POST /api/v1/purchase-orders/{id}/transmissions/resend", "contact_ids", _NO_PO),
        (
            "PATCH /api/v1/sourcing/rfqs/{id}/bids/{bid_id}",
            "evidence_attachment_id requirement_id rfq_line_id",
            _NO_BID,
        ),
        ("POST /api/v1/approvals/tasks/{task_id}/decisions", "assign_project_id", _NO_TASK),
        ("POST /api/v1/approvals/tasks/{task_id}/reassign", "user_ids", _NO_TASK),
        (
            "POST /api/v1/vendors/{id}/documents/{did}/replace",
            "attachment_version_id",
            "B has no vendor document: it needs a stored upload",
        ),
        (
            "PUT /api/v1/requisitions/{id}/amendments/{revision_no}",
            "catalogue_item_id delivery_address_id line_id project_id",
            _NO_AMENDMENT,
        ),
        ("POST /api/v1/warehouses/{id}/stock/assignments", "origin_receipt_id", _NO_STOCK),
        (
            "POST /api/v1/sourcing/rfqs/{id}/amend",
            "line_specifications requisition_line_id",
            _DRAFT_RFQ,
        ),
        ("POST /api/v1/workflows/{id}/versions", "user_ids", _DRAFT_GRAPH),
        ("PUT /api/v1/workflows/{id}/versions/{version}", "user_ids", _DRAFT_GRAPH),
        ("POST /api/v1/sourcing/rfqs/{id}/bids", "vendor_id", _DRAFT_RFQ),
        ("PUT /api/v1/sourcing/rfqs/{id}/evaluation/scores", "criterion_id vendor_id", _EVALUATOR),
    )
    for name in names.split()
}

# Routes whose field lookup needs a particular record of B's in the path: key -> own family.
OWN_PATH_ID: dict[str, str] = {
    "POST /api/v1/vendors/{id}/changes": "vendor_active",  # a draft vendor takes no change
}

# Routes with two record ids where B has no record of the first: key -> reason.
NO_OWN_PARENT: dict[str, str] = {
    "PUT /api/v1/purchase-orders/{id}/attachments/{aid}/vendor-facing": _NO_PO,
}

# Two-id routes where B's own parent refuses before it reads the child: key -> reason.
CHILD_UNREACHED: dict[str, str] = {
    "POST /api/v1/sourcing/rfqs/{id}/bids/{bid_id}/submit": _DRAFT_RFQ,
    "POST /api/v1/sourcing/rfqs/{id}/invitees/{vendor_id}/resend": _DRAFT_RFQ,
}


async def seed_own_parents(app: FastAPI, world: World, b: httpx.AsyncClient) -> list[str]:
    """B creates its own parents and children (nothing of A's)."""
    failed = []
    routes = {r.key: r for r in route_table(app)}
    # SQL: a catalogue item is written only when a requisition line is submitted
    unit = world.own["org_unit"]
    row = world.conn.execute(
        "INSERT INTO catalogue_item (id, org_id, bu_id, line_type, description, normalized, uom_code, last_unit_price, currency, "
        "last_event, last_event_at) VALUES (gen_random_uuid(), %s, %s, 'item', 'B item', 'b item', 'EA', 1, "
        "'USD', 'requested', now()) RETURNING id",
        (world.b_org, unit),
    ).fetchone()
    assert row is not None
    world.own["catalogue_item"] = str(row[0])
    # SQL: POST /sourcing/rfqs needs an approved requisition line, which B has no approval chain for
    row = world.conn.execute(
        "INSERT INTO rfq (id, org_id, number, title, unit_id, currency, owner_id) VALUES "
        "(gen_random_uuid(), %s, 'RFQ-B-1', 'B rfq', %s, 'USD', %s) RETURNING id",
        (world.b_org, unit, world.own["identity"]),
    ).fetchone()
    assert row is not None
    world.own["rfq"] = str(row[0])
    for family, key in OWN_PARENTS.items():
        values = path_values(routes[key], world, foreign=False, own=True)
        assert not isinstance(values, str), values
        response = await call(b, app, world, routes[key], values, foreign=False, only="")
        if response.status_code >= 300:
            failed.append(
                f"B cannot create its own {family}: {response.status_code} {brief(response)}"
            )
            continue
        world.own[family] = response.json()["id"]
    if failed:
        return failed
    # SQL: a second warehouse to transfer to (its code is unique, so the POST cannot be repeated)
    row = world.conn.execute(
        "INSERT INTO warehouse SELECT * FROM jsonb_populate_record(NULL::warehouse, "
        "(SELECT to_jsonb(w) FROM warehouse w WHERE id=%s) || jsonb_build_object("
        "'id', gen_random_uuid(), 'code', 'ZB8', 'name', 'B two')) RETURNING id",
        (world.own["warehouse"],),
    ).fetchone()
    assert row is not None
    world.own["warehouse_to"] = str(row[0])
    # a second vendor, active with a document recipient (SQL: activation is an approval flow)
    key = OWN_PARENTS["vendor"]
    response = await call(b, app, world, routes[key], {}, foreign=False, only="")
    if response.status_code >= 300:
        return [f"B cannot create a second vendor: {brief(response)}"]
    world.own["vendor_active"] = response.json()["id"]
    world.conn.execute(
        "UPDATE vendor SET status='active' WHERE id=%s", (world.own["vendor_active"],)
    )
    response = await b.post(
        f"/api/v1/vendors/{world.own['vendor_active']}/contacts",
        json={
            "type": "service_delivery",
            "name": "B contact",
            "email": "b@example.test",
            "receives_documents": True,
        },
        headers=write_headers(b),
    )
    if response.status_code >= 300:
        return [f"B cannot create a recipient: {brief(response)}"]
    for path, body in (
        (
            "/api/v1/master/vendor_document_type",
            {"code": "ZZD", "name": "B document", "attributes": {"required": False}},
        ),
        (f"/api/v1/requisitions/{world.own['requisition']}/lines", {"lines": [_LINE]}),
    ):
        method = "PUT" if path.endswith("/lines") else "POST"
        response = await b.request(
            method, path, json=body, headers=write_headers(b, **{"If-Match": '"1"'})
        )
        if response.status_code >= 300:
            failed.append(f"B cannot seed {path}: {response.status_code} {brief(response)}")
        elif method == "PUT":
            world.own["requisition_line"] = response.json()["rows"][0]["id"]
    return failed


async def sweep_nested(
    app: FastAPI, world: World, b: httpx.AsyncClient, routes: list[Route]
) -> list[str]:
    """What the main sweep cannot reach on routes with a path id: body and query ids behind B's own
    path ids, and a child id of A's behind B's own parent. Nothing is skipped without a listing."""
    spec, failures = app.openapi(), []
    for route in routes:
        ids = [n for n in route.params if n not in SELECTORS and n != "type"]  # the Bin's type
        if route.key in EXEMPT or not ids:
            continue
        mine = path_values(route, world, foreign=False, own=True)
        theirs = path_values(route, world, foreign=True)
        random_ids = path_values(route, world, foreign=False)
        if isinstance(mine, str) or isinstance(theirs, str) or isinstance(random_ids, str):
            failures.append(f"{route.key}: cannot build path values")
            continue
        if route.key in OWN_PATH_ID:
            mine["id"] = world.own[OWN_PATH_ID[route.key]]
        owned = [n for n in ids if str(mine[n]) in world.own.values()]
        if len(ids) > 1:
            if ids[0] not in owned:
                if route.key not in NO_OWN_PARENT:
                    failures.append(
                        f"{route.key}: B has no {ids[0]} of its own and it is not listed"
                    )
            else:
                parent = {ids[0]: mine[ids[0]]}
                hit = await call(b, app, world, route, theirs | parent, foreign=False, only="")
                miss = await call(b, app, world, route, random_ids | parent, foreign=False, only="")
                label = f"{route.key} (own parent, A's child)"
                if route.key in CHILD_UNREACHED:
                    failures += [f"{label}: leaks A's {x}" for x in leaks(readable(hit), world)]
                    if hit.status_code == 404:
                        failures.append(f"{label}: listed as unreached but 404s; drop the entry")
                else:
                    failures += judge(label, hit, world)
                if not same_problem(hit, miss):
                    failures.append(f"{label}: differs from a random child: {brief(hit)}")
        fields = sorted({n for _, n in uuid_fields(spec, openapi_operation(app, route))})
        for name in [n for n in fields if n not in NOT_A_RECORD]:
            if len(owned) < len(ids):
                if (route.key, name) not in NESTED_UNREACHED:
                    failures.append(
                        f"{route.key} [{name}]: B owns no record for the path, and it is not listed"
                    )
                continue
            hit = await call(b, app, world, route, mine, foreign=True, only=name)
            miss = await call(b, app, world, route, mine, foreign=False, only=name)
            failures += field_failures(
                route,
                name,
                hit,
                miss,
                world,
                f"{route.key} [{name}] (own parent)",
                unreached=NESTED_UNREACHED,
            )
    return failures


# GET routes whose A-admin answer is legitimately not 200 even with A's real ids; key -> reason.
A_NOT_200: dict[str, str] = {
    "GET /api/v1/fx/rates": "422: global ECB reference data, no rate ingested in the sweep world",
    "GET /readyz": "503 in the test world: no cloud dependencies to probe",
    "GET /internal/health/quota": "503 in the test world: the cloud quota collectors have no credentials",
    "GET /api/v1/operator/graduation": "404 for a tenant administrator: an operator-only route",
    "GET /api/v1/invitations/by-token": "404: the invitation token is the credential, none is sent",
    "GET /api/v1/sourcing/rfqs/{id}/invitee-candidates": "409: only a draft RFQ takes invitees; A has none",
    "GET /api/v1/organization/export/{id}/parts/{n}": "500: the part is a stored object the sweep never writes",
    "GET /api/v1/workflows/{id}/versions/{version}/route-preview": "422: preview needs a document to route",
}


async def a_reads(
    app: FastAPI, world: World, a: httpx.AsyncClient, routes: list[Route]
) -> list[str]:
    """Not vacuous: as A's administrator every swept GET-by-id answers 200 (each mapped id is real)."""
    failures = []
    for route in routes:
        if route.method != "GET" or route.key in EXEMPT or route.key in A_NOT_200:
            continue
        values = path_values(route, world, foreign=True)
        if isinstance(values, str):
            continue  # reported by the sweep itself
        has_ids = any(name not in SELECTORS for name in route.params)
        # a selector-only route is read as it is, so a wrong selector (an unknown KPI code) fails here
        response = await call(
            a, app, world, route, values, foreign=True, only=None if has_ids else ""
        )
        if not has_ids and response.status_code >= 300:  # a required filter: name A's own ids
            response = await call(a, app, world, route, values, foreign=True)
        if response.status_code not in (200, 204):
            failures.append(
                f"{route.key}: A's own administrator gets {response.status_code}: {response.text[:160]}"
            )
    return failures


async def search_and_exports(
    app: FastAPI, world: World, a: httpx.AsyncClient, b: httpx.AsyncClient
) -> list[str]:
    """Search for A's marker, and every export in every format, as B (decoded, then searched)."""
    failures = []
    found = await a.get("/api/v1/search", params={"q": world.marker})
    if world.marker.lower() not in found.text.lower():
        failures.append("search: A's own search does not find A's marker, so the check is vacuous")
    seen = await b.get("/api/v1/search", params={"q": world.marker})
    failures += [f"search: B's search leaks A's {leak}" for leak in leaks(readable(seen), world)]
    if seen.status_code != 200 or parse_json(seen) is None:
        failures.append(f"search: unexpected answer {seen.status_code}")
    for fmt in ("html", "pdf", "xlsx"):
        mine = await a.get("/api/v1/reporting/export", params={"format": fmt})
        if world.marker.lower() not in decode(mine).lower():
            failures.append(f"export {fmt}: A's own export does not hold A's marker (vacuous)")
        theirs = await b.get("/api/v1/reporting/export", params={"format": fmt})
        if theirs.status_code != 200:
            failures.append(f"export {fmt}: B's own export answers {theirs.status_code}")
        failures += [
            f"export {fmt}: B's export leaks A's {leak}" for leak in leaks(readable(theirs), world)
        ]
    return failures


AGGREGATES: tuple[tuple[str, dict[str, str]], ...] = (
    ("/api/v1/reporting/summaries", {}),
    ("/api/v1/reporting/drill", {}),
    (
        "/api/v1/reporting/time-series",
        {"grain": "month", "period": "range", "from": "2026-01-01", "to": "2026-12-31"},
    ),
    ("/api/v1/reporting/time-series/mine", {"grain": "month", "period": "fiscal_year"}),
    ("/api/v1/budget/summary", {}),
    ("/api/v1/vendors/counts", {}),
    ("/api/v1/reporting/kpis/", {}),
)

# numeric leaves that are not business figures (schema versions, page sizes): last key -> reason
NOT_BUSINESS_NUMBER: dict[str, str] = {
    "version": "schema or definition version, not a count",
    "number": "a time-series bucket's position in the fiscal year (1 to 12)",
}

# aggregates A's own admin may read as all-zero without making the check vacuous: key -> reason
A_ZERO_OK: dict[str, str] = {
    "/api/v1/reporting/kpis/budget.utilization/values": "null when A's allocated total is 0",
    "/api/v1/reporting/summaries": "status of the published summaries, no money figures",
    "/api/v1/reporting/kpis/": "the KPI catalogue, definitions only",
    "/api/v1/reporting/time-series/mine": "A's administrator owns no project, so 'mine' is empty",
}


def figures(response: httpx.Response) -> list[str]:
    document = parse_json(response)
    return [
        f"{path}={value}"
        for path, value in numbers(document)
        if float(value) != 0 and path.rsplit(".", 1)[-1].split("[")[0] not in NOT_BUSINESS_NUMBER
    ]


async def aggregates_are_zero(
    world: World, a: httpx.AsyncClient, b: httpx.AsyncClient
) -> list[str]:
    """Every aggregate, same request for A and B, no A filter: A reads figures, B reads none.
    A breakdown needs a dimension, so each tenant names its own."""
    failures = []
    requests = list(AGGREGATES)
    kpis = await a.get("/api/v1/reporting/kpis/")
    for kpi in parse_json(kpis) or []:
        requests.append((f"/api/v1/reporting/kpis/{kpi['code']}/values", {}))
        requests.append((f"/api/v1/reporting/kpis/{kpi['code']}/mine", {}))
    if len(requests) < 8:
        failures.append(f"aggregates: only {len(requests)} requests built, the check is vacuous")
    both = [(path, params, params) for path, params in requests]
    for path in ("/api/v1/reporting/breakdown", "/api/v1/reporting/breakdown/mine"):
        axes = ({"group_id": str(world.ids["label_group"])}, {"group_id": world.own["dimension"]})
        both.append((path, *axes))
    for path, a_params, b_params in both:
        mine, theirs = await a.get(path, params=a_params), await b.get(path, params=b_params)
        for who, response in (("A", mine), ("B", theirs)):
            if response.status_code != 200:
                failures.append(f"{path} as {who}: {response.status_code} {brief(response)}")
        if mine.status_code != 200 or theirs.status_code != 200:
            continue
        failures += [f"{path}: B reads {n}, not zero" for n in figures(theirs)]
        if not figures(mine) and path not in A_ZERO_OK and not path.endswith("/mine"):
            failures.append(
                f"{path}: A's own read is all zero, so B's zero proves nothing: {brief(mine)[:300]}"
            )
    return failures


def refresh_summaries(world: World) -> None:
    """The nightly ledger_day build, for both tenants: without it every time series reads zero."""
    from flo.kernel.tenancy.context import Scope
    from flo.modules.reporting import summaries

    for org in (world.a_org, world.b_org):
        assert summaries.refresh_org(world.conn, Scope(org)) == "refreshed"


def run_jobs(world: World) -> None:
    """One runner pass over every queued job (the export builds), as the cron tick does it."""
    import random

    import psycopg

    from flo.api.authz_factory import production_authorization_resolver
    from flo.kernel.jobs.runner import JobRunner
    from flo.modules.reporting import service
    from tests.restricted_login import ROLE

    def connect() -> Any:
        # As production does: opened from tests/, so the login would otherwise skip RLS.
        conn = psycopg.connect(world.url, options=f"-c role={ROLE}")
        assert conn.execute("SELECT current_user").fetchone() == (ROLE,)
        conn.commit()
        return conn

    with psycopg.connect(world.url) as conn:
        conn.execute("UPDATE job SET run_after=now() WHERE state='queued'")
    with connect() as conn:
        JobRunner(
            conn,
            {
                service.EXPORT_JOB_KIND: service.export_job_handler(
                    connect, production_authorization_resolver, lambda: world.storage
                )
            },
            random_fraction=random.random,
        ).run(25.0)


async def background_exports(world: World, a: httpx.AsyncClient, b: httpx.AsyncClient) -> list[str]:
    """Background exports in every format, as B: request, run the job, open the file, search it."""
    failures, requested = [], {}
    for who, client in (("A", a), ("B", b)):
        for fmt in ("html", "pdf", "xlsx"):
            made = await client.post(
                "/api/v1/reporting/exports", json={"format": fmt}, headers=write_headers(client)
            )
            if made.status_code != 202:
                failures.append(
                    f"background export {fmt} as {who}: {made.status_code} {made.text[:200]}"
                )
                continue
            requested[(who, fmt)] = made.json()["id"]
    run_jobs(world)
    for (who, fmt), export_id in requested.items():
        client = a if who == "A" else b
        got = await client.get(f"/api/v1/reporting/exports/{export_id}/file")
        if got.status_code != 200:
            failures.append(f"background export {fmt} as {who}: file answers {got.status_code}")
            continue
        text = decode(got)
        if who == "A" and world.marker.lower() not in text.lower():
            failures.append(f"background export {fmt}: A's own file lacks A's marker (vacuous)")
        if who == "B":
            failures += [
                f"background export {fmt}: B's file leaks A's {x}" for x in leaks(text, world)
            ]
    return failures


# Non-DELETE writes that answer 404 to A's own administrator even with a real id; key -> reason.
A_WRITE_404: dict[str, str] = {
    "POST /api/v1/warehouses/{id}/stock/returns": "a return needs an open custodian assignment, which no seed flow reaches without an RFQ-free receipt (UNSEEDED_FAMILIES)",
}


async def a_writes(
    app: FastAPI, world: World, a: httpx.AsyncClient, routes: list[Route]
) -> list[str]:
    """Not vacuous for writes: A's administrator never gets 404 from a swept write (DELETE excluded:
    it would remove the rows the rest of the module reads). Run last: it changes A's data."""
    failures = []
    for route in routes:
        if route.method in ("GET", "DELETE") or route.key in EXEMPT or route.key in A_WRITE_404:
            continue
        if not any(name not in SELECTORS for name in route.params):
            continue
        values = path_values(route, world, foreign=True)
        if isinstance(values, str):
            continue
        response = await call(a, app, world, route, values, foreign=True)
        if response.status_code == 404:
            failures.append(f"{route.key}: A's own administrator gets 404: {response.text[:200]}")
    return failures
