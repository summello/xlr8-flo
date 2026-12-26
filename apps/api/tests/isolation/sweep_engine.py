"""Route table, id maps, request builder and response checks for the cross-tenant sweep.

The sweep is driven by the app's own route table: every route is classified, every path parameter
is mapped to one of A's real ids or to a selector value, and a route nobody classified fails the
test by name (E19-S01, TEN-010, ACC-004, SEC-008).
"""

from __future__ import annotations

import io
import json
import re
import zipfile
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any
from urllib.parse import unquote
from uuid import uuid4

import httpx
from fastapi import FastAPI
from fastapi.routing import APIRoute

from flo.kernel.authz import _api_routes
from tests.isolation.sweep_world import AMOUNT_PATTERN, World

PATH_PARAM = re.compile(r"{(\w+)(?::\w+)?}")
UUID_TEXT = re.compile(
    r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"
)
SCRUB = re.compile(r'"(correlation_id|instance|request_id|trace_id)"\s*:\s*"[^"]*"')

# Path parameters that select no tenant record, with the value a real request would carry.
SELECTORS: dict[str, str | int] = {
    "grid_id": "projects",
    "key": "funding_mode",
    "event": "approval.outcome",
    "kind": "department",
    "version": 1,
    "line_no": 1,
    "number": 1,
    "revision_no": 1,
    "n": 1,  # a part number of a tenant export
    "fiscal_year": 2026,
    "name": "projects",
    "code": "budget.utilization",
    "document_type": "requisition",
}

# A selector value that differs on one route: path -> {param: value}
ROUTE_SELECTORS: dict[str, dict[str, str | int]] = {
    "/api/v1/projects/lookups/{kind}": {"kind": "people"},
}

# Param name -> family of A's ids, where one name always means one family.
PARAM_FAMILY: dict[str, str] = {
    "project_id": "project",
    "unit_id": "org_unit",
    "user_id": "identity",
    "identity_id": "identity",
    "grant_id": "user_role",
    "session_id": "auth_session",
    "task_id": "approval_task",
    "tag_id": "label_tag",
    "line_id": "requisition_line",
    "contact_id": "vendor_contact",
    "bid_id": "bid",
    "cid": "vendor_change",
    "sid": "vendor_score",
    "mid": "project_milestone",
    "phase_id": "project_phase",
    "risk_id": "project_risk",
    "location_id": "warehouse_location",
    "count_id": "stock_count",
    "movement_id": "stock_movement",
    "po_id": "purchase_order",
    "rid": "rfq_requirement",
    "vendor_id": "vendor",
    "aid": "attachment",
    "vid": "vendor_questionnaire",
}

# Route template prefix -> family of its `id` (and, for `did`, see below). Longest prefix wins.
ID_FAMILY: dict[str, str] = {
    "/api/v1/auth/assistants": "assistant_connection",
    "/api/v1/organization/ai-assistants": "assistant_connection",
    "/api/v1/admin/email-suppressions": "email_suppression",
    "/api/v1/approvals/delegations": "approval_delegation",
    "/api/v1/approvals/instances": "approval_instance",
    "/api/v1/assets": "fixed_asset",
    "/api/v1/attachments": "attachment",
    "/api/v1/budget/change-requests": "budget_change_request",
    "/api/v1/budget/manual-actuals": "manual_actual",
    "/api/v1/custom-fields": "custom_field_definition",
    "/api/v1/fiscal/periods": "fiscal_period",
    "/api/v1/imports": "import_batch",
    "/api/v1/invitations": "invitation",
    "/api/v1/label-groups": "label_group",
    "/api/v1/master": "master_record",
    "/api/v1/notes": "note",
    "/api/v1/notifications": "notification",
    "/api/v1/org/units/{unit_id}/addresses": "org_address",
    "/api/v1/org/units": "org_unit",
    "/api/v1/projects": "project",
    "/api/v1/purchase-orders": "purchase_order",
    "/api/v1/organization/export": "tenant_export",
    "/api/v1/reporting/exports": "report_export",
    "/api/v1/reporting/shared-views": "shared_view",
    "/api/v1/requisitions": "requisition",
    "/api/v1/sourcing/rfqs": "rfq",
    "/api/v1/vendors": "vendor",
    "/api/v1/warehouses": "warehouse",
    "/api/v1/workflows": "workflow_definition",
}

# document_type value -> family of document_id
DOCUMENT_FAMILY = {
    "requisition": "requisition",
    "project": "project",
    "purchase_order": "purchase_order",
    "vendor": "vendor",
    "rfq": "rfq",
}

# The Bin's {type} value -> family of its id
BIN_FAMILY = {
    "requisition": "requisition",
    "project": "project",
    "workflow_version": "workflow_definition",
}


def variants(route: Route) -> list[str] | list[None]:
    """The document types a route is swept once for, or [None]."""
    if "document_type" in route.params:
        return list(DOCUMENT_FAMILY)
    if route.path.startswith("/api/v1/bin/{type}"):
        return list(BIN_FAMILY)
    return [None]


# Body and query fields that carry one of A's ids. Anything else uuid-shaped gets a random id.
REFERENCE_FAMILY: dict[str, str] = {
    "bu_id": "org_unit",
    "unit_id": "org_unit",
    "unit_ids": "org_unit",
    "project_id": "project",
    "parent_id": "project",
    "main_project_id": "project",
    "vendor_id": "vendor",
    "requisition_id": "requisition",
    "requisition_line_id": "requisition_line",
    "rfq_line_id": "rfq_line",
    "rfq_id": "rfq",
    "award_id": "award",
    "bid_id": "bid",
    "po_id": "purchase_order",
    "purchase_order_id": "purchase_order",
    "delivery_address_id": "org_address",
    "ship_to_id": "org_address",
    "address_id": "org_address",
    "catalogue_item_id": "catalogue_item",
    "attachment_id": "attachment",
    "evidence_attachment_id": "attachment",
    "owner_id": "identity",
    "delegate_id": "identity",
    "delegator_id": "identity",
    "user_id": "identity",
    "identity_id": "identity",
    "sponsor_ids": "identity",
    "warehouse_id": "warehouse",
    "location_id": "warehouse_location",
    "group_id": "label_group",
    "tag_id": "label_tag",
    "tag": "label_tag",
    "no_value": "label_group",
    "workflow_id": "workflow_definition",
    "role_id": "role",
    "task_id": "approval_task",
    "instance_id": "approval_instance",
    "asset_id": "fixed_asset",
    "from_project_id": "project",
    "to_project_id": "project",
    "source_project_id": "project",
    "target_project_id": "project",
    "scope_id": "org_unit",
    "assign_project_id": "project",
    "attachment_version_id": "attachment_version",
    "available_in": "org_unit",
    "contact_ids": "vendor_contact",
    "criterion_id": "rfq_criterion",
    "custodian_id": "identity",
    "custodian_ids": "identity",
    "from_location_id": "warehouse_location",
    "to_location_id": "warehouse_location",
    "to_warehouse_id": "warehouse",
    "ids": "project",
    "item_id": "catalogue_item",
    "line_id": "requisition_line",
    "mentions": "identity",
    "no_value_ids": "label_group",
    "tag_ids": "label_tag",
    "phase_id": "project_phase",
    "propagate_from": "custom_field_definition",
    "requirement_id": "rfq_requirement",
    "run_id": "reconcile_run",
    "ship_to_address_id": "org_address",
    "sponsor_id": "identity",
    "sub_project_id": "project",
    "user_ids": "identity",
    "assignment_id": "stock_assignment",
    "origin_receipt_id": "stock_movement",
    "template_id": "rfq_template",
    # ids carried by a dict: its keys go by the field's name, its values by the name plus "{}"
    "line_specifications": "rfq_line",
    "groups": "label_group",
    "groups{}": "label_tag",
}

# Request values the schema leaves untyped, so an id in one cannot be found by walking it:
# field -> what it holds. A new one fails the sweep by name until somebody reads it.
UNTYPED: dict[str, str] = {
    "answers{}": "a file answer names an attachment, which must sit on the same vendor: "
    "tests/vendors/test_questionnaire.py",
    "attributes{}": "master data attributes: flags, codes and texts",
    "custom_fields{}": "a reference value names a record, refused when another tenant's: "
    "tests/customfields/test_values.py",
    "default_value": "a reference field refuses a default",
    "expression{}": "a rule's reference constant goes through the same check as custom_fields",
    "options": "a question's choices",
    "validation{}": "limits, options and the kind of record a reference names, never an id",
    "value": "organization settings: flags, numbers and texts (org/settings.py)",
    "views{}": "the caller's own saved grid views, stored and returned as sent",
    "when{}": "workflow conditions over typed fields; no field type is a record id",
}

# A uuid-shaped query or body field that names no tenant record: field -> reason.
NOT_A_RECORD: dict[str, str] = {
    "cursor": "opaque paging cursor",
    "org_id": "POST /auth/organization picks a membership; exempt and checked by test_multi_org",
    "with_rfq": "a filter flag, not an id",
    "source_id": "ledger source document id, filtered inside the caller's own project",
}

# Families A cannot be seeded with through any request: reference -> reason. A reference to one
# of these is swept with a random id only, and the gap is named here instead of passing silently.
UNSEEDED_FAMILIES: dict[str, str] = {
    "stock_assignment": "needs a custodian assignment flow with an RFQ-free receipt",
    "rfq_criterion": "criteria exist only on an RFQ in evaluation",
}

# Fields whose family depends on the route: (route key, field) -> family.
ROUTE_FIELD_FAMILY: dict[tuple[str, str], str] = {
    ("POST /api/v1/org/units", "parent_id"): "org_unit",
    ("PATCH /api/v1/org/units/{id}", "parent_id"): "org_unit",
}


# Strings a pattern or a decimal check rejects when the generator writes free text.
STRING_VALUES: dict[str, str] = {
    "quantity": "1.0000",
    "amount": "10.0000",
    "currency": "USD",
    "code": "ZB9",
    "key": "zz_sweep",
    "id": "start",  # a workflow graph node, the only text id in a request body
    "role_code": "executive-viewer",
}


@dataclass(frozen=True)
class Route:
    method: str
    path: str
    route: APIRoute

    @property
    def key(self) -> str:
        return f"{self.method} {self.path}"

    @property
    def params(self) -> list[str]:
        return PATH_PARAM.findall(self.path)


def route_table(app: FastAPI) -> list[Route]:
    found = {
        (method, route.path): route
        for route in _api_routes(app.routes)
        for method in (route.methods or ())
        if method not in ("HEAD", "OPTIONS")
    }
    return [Route(m, p, r) for (m, p), r in sorted(found.items())]


def openapi_operation(app: FastAPI, route: Route) -> dict[str, Any]:
    return app.openapi()["paths"].get(route.path, {}).get(route.method.lower(), {})  # type: ignore[no-any-return]


def resolve(spec: dict[str, Any], schema: dict[str, Any]) -> dict[str, Any]:
    while "$ref" in schema:
        node: Any = spec
        for part in schema["$ref"].lstrip("#/").split("/"):
            node = node[part]
        schema = node
    return schema


def uuid_kind(spec: dict[str, Any], schema: dict[str, Any]) -> str | None:
    """'one' for a uuid, 'many' for an array of them, None otherwise."""
    schema = resolve(spec, schema)
    for option in schema.get("anyOf", [schema]):
        option = resolve(spec, option)
        if option.get("format") == "uuid":
            return "one"
        if option.get("type") == "array":
            if uuid_kind(spec, option.get("items", {})) == "one":
                return "many"
    return None


class Builder:
    """Builds schema-valid values; marks free text; swaps in A's ids or random ones.

    `only` names the one reference field under test: it carries A's id (foreign) or a random one,
    optional references are left out, and required references of its own family follow it."""

    def __init__(
        self,
        spec: dict[str, Any],
        world: World,
        *,
        foreign: bool,
        only: str | None = None,
        route_key: str = "",
    ) -> None:
        self.spec, self.world, self.foreign = spec, world, foreign
        self.only, self.route_key = only, route_key
        self.missing: set[str] = set()

    def family(self, name: str) -> str | None:
        return ROUTE_FIELD_FAMILY.get((self.route_key, name)) or REFERENCE_FAMILY.get(name)

    def reference(self, name: str) -> str:
        family = self.family(name)
        follows = self.only is None or family == self.family(self.only)
        if not follows and family in self.world.own:
            return self.world.own[family]  # B's own record: only the field under test can 404
        if not (self.foreign and follows):
            return str(uuid4())
        found = self.world.ids.get(family) if family else None
        if found is None:
            if family:
                self.missing.add(family)
            return str(uuid4())
        return str(found)

    def holds(self, schema: dict[str, Any], name: str) -> bool:
        """Is the field under test this one (`name`), or somewhere inside its schema?"""
        return bool(self.only) and self.only in id_names(self.spec, schema, name)

    def wanted(self, field: str, sub: dict[str, Any], required: bool) -> bool:
        if required or self.holds(sub, field):
            return True
        if not uuid_kind(self.spec, sub) or field not in REFERENCE_FAMILY:
            return False
        return self.only is None

    def value(self, schema: dict[str, Any], name: str, depth: int = 0) -> Any:
        schema = resolve(self.spec, schema)
        # a default never stands in for the field under test, or A's id would not leave the test
        if "default" in schema and depth > 0 and not self.holds(schema, name):
            return schema["default"]
        for key in ("anyOf", "oneOf"):
            if key in schema:
                options = [o for o in schema[key] if resolve(self.spec, o).get("type") != "null"]
                tested = [o for o in options if self.holds(o, name)]
                return self.value((tested or options)[0], name, depth)
        if "allOf" in schema:
            return self.value(schema["allOf"][0], name, depth)
        if "const" in schema:
            return schema["const"]
        if "enum" in schema:
            return schema["enum"][0]
        kind = schema.get("type")
        if kind == "string":
            text_format = schema.get("format")
            if text_format == "uuid":
                return self.reference(name)
            if text_format == "date":
                return "2026-03-15"
            if text_format == "date-time":
                return "2026-03-15T10:00:00Z"
            if text_format == "email":
                return "zz.sweep@example.test"
            if name in STRING_VALUES:
                return STRING_VALUES[name]
            text = f"{self.world.marker.replace('ZZA', 'ZZB')} {name}"
            if "email" in name:
                return "zz.sweep@example.test"
            if "pattern" in schema:
                return schema.get("examples", [text])[0]
            low, high = schema.get("minLength", 0), schema.get("maxLength", 10_000)
            return (text + "x" * low)[:high] if len(text) > high else text.ljust(low, "x")
        if kind == "integer":
            return int(
                schema.get("minimum", 1)
            )  # a bound arrives as a float; strict ints refuse it
        if kind == "number":
            return schema.get("minimum", 1)
        if kind == "boolean":
            return False
        if kind == "array":
            item = schema.get("items", {})
            if uuid_kind(self.spec, item) == "one":
                return [self.reference(name)]
            # one element when the field under test sits inside the array, so it is really sent
            filled = schema.get("minItems", 0) or self.holds(item, name)
            return [self.value(item, name, depth + 1)] if filled else []
        if kind == "object" or "properties" in schema:
            body: dict[str, Any] = {}
            required = set(schema.get("required", []))
            for field, sub in schema.get("properties", {}).items():
                if self.wanted(field, sub, field in required):
                    body[field] = self.value(sub, field, depth + 1)
            entry = schema.get("additionalProperties")
            if isinstance(entry, dict) and self.holds(schema, name):
                keyed = uuid_kind(self.spec, schema.get("propertyNames", {}))
                key = self.reference(name) if keyed else "key"
                body[key] = self.value(entry, name + "{}", depth + 1)
            return body
        return None


def fields_in(
    spec: dict[str, Any], schema: dict[str, Any], name: str
) -> Iterator[tuple[str, dict[str, Any]]]:
    """Every (name, schema) at any depth, `name` included. The values of a dict are `name{}`.
    A schema that contains itself is entered once: its second pass holds the same fields."""

    def walk(node: dict[str, Any], name: str, inside: frozenset[str]) -> Iterator[Any]:
        while "$ref" in node:
            if node["$ref"] in inside:
                return
            inside |= {node["$ref"]}
            node = resolve(spec, {"$ref": node["$ref"]})
        yield name, node
        for option in (o for key in ("anyOf", "oneOf", "allOf") for o in node.get(key, [])):
            yield from walk(option, name, inside)
        for field, sub in node.get("properties", {}).items():
            yield from walk(sub, field, inside)
        if "items" in node:
            yield from walk(node["items"], name, inside)
        for item in node.get("prefixItems", []):
            yield from walk(item, name, inside)
        if "propertyNames" in node:
            yield from walk({"type": "string"} | node["propertyNames"], name, inside)
        entry = node.get("additionalProperties")
        if entry is True:  # pydantic's dict[str, Any]
            entry = {}
        if isinstance(entry, dict):
            yield from walk(entry, name + "{}", inside)

    return walk(schema, name, frozenset())


def id_names(spec: dict[str, Any], schema: dict[str, Any], name: str) -> set[str]:
    return {n for n, node in fields_in(spec, schema, name) if node.get("format") == "uuid"}


def request_schemas(operation: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """(where, name, schema) of each query parameter and the JSON body ('q'/'b')."""
    found = [
        ("q", parameter["name"], parameter.get("schema", {}))
        for parameter in operation.get("parameters", [])
        if parameter["in"] == "query"
    ]
    content = operation.get("requestBody", {}).get("content", {})
    if "application/json" in content:
        found.append(("b", "body", content["application/json"]["schema"]))
    return found


def uuid_fields(spec: dict[str, Any], operation: dict[str, Any]) -> list[tuple[str, str]]:
    """Every (where, field) in the request that holds a record id: body, query ('b'/'q')."""
    return sorted(
        {
            (where, found)
            for where, name, schema in request_schemas(operation)
            for found in id_names(spec, schema, name)
        }
    )


def untyped_fields(spec: dict[str, Any], operation: dict[str, Any]) -> set[str]:
    """Fields whose schema says nothing about the value, so an id in one would go unseen."""
    says = {"type", "anyOf", "oneOf", "allOf", "enum", "const"}
    return {
        found
        for _, name, schema in request_schemas(operation)
        for found, node in fields_in(spec, schema, name)
        if not says & set(node) and "format" not in node
    }


def carries(value: Any, name: str) -> bool:
    """Does a built request part hold a value under this field name, at any depth?"""
    if isinstance(value, dict):
        held = value.get(name.removesuffix("{}"))
        if name.endswith("{}"):  # the values of a dict, not its keys
            held = isinstance(held, dict) and any(held.values())
        return bool(held) or any(carries(v, name) for v in value.values())
    return isinstance(value, list) and any(carries(v, name) for v in value)


def path_values(
    route: Route,
    world: World,
    *,
    foreign: bool,
    document: str | None = None,
    own: bool = False,
) -> dict[str, str | int] | str:
    """Concrete path parameters, or the reason this route cannot be built.

    `document` picks the document_type of a /documents route or the type of a Bin route;
    `own` puts B's own record (`world.own`) in place of the random id, where B
    has one of that family."""
    values: dict[str, str | int] = {}
    document = document or str(SELECTORS["document_type"])
    for name in route.params:
        if name == "key" and "vendor-questionnaires" in route.path:
            family = "vendor_question"  # a question key names a record here; elsewhere a selector
            found = world.ids.get(family)
            if found is None:
                return f"A has no {family} row for {route.key}"
            values[name] = str(found) if foreign else uuid4().hex
            continue
        if name == "revision_no" and "/amendments/" in route.path:
            found = world.ids.get("amendment_revision")
            if found is None:
                return f"A has no open amendment for {route.key}"
            values[name] = int(found) if foreign else 999  # type: ignore[call-overload]
            continue
        if name in SELECTORS and name != "document_type":
            values[name] = ROUTE_SELECTORS.get(route.path, {}).get(name, SELECTORS[name])
            continue
        if name == "document_type":
            values[name] = document
            continue
        if name == "type" and route.path.startswith("/api/v1/bin/"):
            values[name] = document
            continue
        if name == "id" and route.path.startswith("/api/v1/bin/{type}"):
            family = BIN_FAMILY[document]
        elif name == "document_id":
            family = DOCUMENT_FAMILY[str(document)]
        elif name == "did":
            family = "vendor_document" if "/documents/" in route.path else "vendor_score_dispute"
        elif name == "id":
            matches = [p for p in ID_FAMILY if route.path.startswith(p)]
            if not matches:
                return f"no id family for {route.key}"
            family = ID_FAMILY[max(matches, key=len)]
        elif name in PARAM_FAMILY:
            family = PARAM_FAMILY[name]
        else:
            return f"unmapped path parameter {name!r} in {route.key}"
        if name == "aid" and "/purchase-orders/" in route.path:
            family = "po_attachment"
        if name == "id" and "/amendments" in route.path:
            family = "amended_requisition"
        if name == "id" and route.path.startswith("/api/v1/vendors/{id}/onboarding"):
            family = "onboarding_vendor"
        found = world.ids.get(family)
        if found is None:
            return f"A has no {family} row for {route.key}"
        if foreign:
            values[name] = str(found)
        elif own:
            values[name] = world.own.get(family) or str(uuid4())
        else:
            values[name] = str(uuid4())
    return values


def fill(path: str, values: dict[str, str | int]) -> str:
    return PATH_PARAM.sub(lambda m: str(values[m.group(1)]), path)


def scrub(text: str) -> str:
    return SCRUB.sub('"\\1":"-"', text)


def sent_ids(response: Any) -> set[str]:
    """Uuids B itself put in the request (path, query, body): a problem may echo them back."""
    request = response.request
    try:
        body = request.content.decode("utf-8", "replace")
    except httpx.RequestNotRead:  # a streamed multipart upload: the ids are in the URL
        body = ""
    text = str(request.url) + body
    return {match.lower() for match in UUID_TEXT.findall(unquote(text))}


def unsent(response: Any) -> str:
    text = scrub(response.text)
    for value in sent_ids(response):
        text = re.sub(value, "-", text, flags=re.I)
    return text


def same_problem(a: Any, b: Any) -> bool:
    return bool(a.status_code == b.status_code and unsent(a) == unsent(b))


def decode(response: Any) -> str:
    """The text a person would read in the response: unzip XLSX, extract PDF text, strip HTML."""
    kind = response.headers.get("content-type", "")
    if "spreadsheetml" in kind or response.content[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(response.content)) as book:
            return " ".join(
                book.read(name).decode("utf-8", "replace")
                for name in book.namelist()
                if name.endswith(".xml")
            )
    if "pdf" in kind or response.content[:4] == b"%PDF":
        from pypdf import PdfReader

        return " ".join(
            page.extract_text() for page in PdfReader(io.BytesIO(response.content)).pages
        )
    text = response.text
    if "html" in kind:
        text = re.sub(r"<[^>]+>", " ", text)
    return text


def readable(response: Any) -> str:
    """What the response tells B, minus what B itself sent: the request path and a search echo."""
    text = decode(response)
    for value in sent_ids(response):
        text = re.sub(value, "-", text, flags=re.I)
    text = text.replace(response.request.url.path, "").replace(
        unquote(response.request.url.path), ""
    )
    text = re.sub(r'"q"\s*:\s*"[^"]*"', '"q":""', text)
    return SCRUB.sub('"\\1":"-"', text)


def leaks(text: str, world: World) -> list[str]:
    """What of A's appears in `text`: the marker, the distinctive amount, any of A's ids."""
    found = []
    lowered = text.lower()
    if world.marker.lower() in lowered:
        found.append("marker")
    if AMOUNT_PATTERN.search(text):
        found.append("amount")
    ids = {match.lower() for match in UUID_TEXT.findall(text)}
    mine = {value.lower() for value in world.a_ids}
    if ids & mine:
        found.append("A ids " + ",".join(sorted(ids & mine)[:3]))
    return found


def numbers(node: Any, path: str = "") -> list[tuple[str, Any]]:
    """Every numeric leaf (JSON number or decimal string) in a JSON document."""
    found: list[tuple[str, Any]] = []
    if isinstance(node, dict):
        for key, value in node.items():
            found += numbers(value, f"{path}.{key}")
    elif isinstance(node, list):
        for index, value in enumerate(node):
            found += numbers(value, f"{path}[{index}]")
    elif isinstance(node, bool) or node is None:
        pass
    elif isinstance(node, (int, float)):
        found.append((path, node))
    elif isinstance(node, str) and re.fullmatch(r"-?\d+\.\d+", node):
        found.append((path, node))
    return found


def parse_json(response: Any) -> Any:
    try:
        return json.loads(response.text)
    except ValueError:
        return None
