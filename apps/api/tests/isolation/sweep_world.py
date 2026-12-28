"""The two tenants and the real app behind the cross-tenant sweep (E19-S01, TEN-010).

Tenant A is the demo tenant (every module composed by `flo.api.demo`) with a marker in every
free-text field and a distinctive amount; tenant B is an empty organization whose administrator
holds every permission. Both are driven through real sessions of the real `flo.api.health.app`.
"""
# ruff: noqa: E501 -- SQL and one-line assertions read better unwrapped

from __future__ import annotations

import json
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID, uuid4

import httpx
import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

from flo.api import demo
from flo.api.collaboration import get_collaboration_storage
from flo.api.imports import get_import_storage
from flo.kernel.session import CSRF_COOKIE_NAME, CSRF_HEADER_NAME
from flo.modules.org import demo_data as data
from tests.isolation.test_real_sessions import login
from tests.org.test_bootstrap import create, settings

PASSWORD = "disposable bootstrap test passphrase"
ORIGIN_SECRET = "o" * 40
AMOUNT = "7771113.37"  # A's distinctive amount: it must appear in no B response, in any rendering
AMOUNT_PATTERN = re.compile(r"7[\s,.']?771[\s,.']?113([.,]37)?")
A_EMAIL = "demo.admin@example.com"
B_EMAIL = "second@example.test"


class MemoryStorage:
    """One in-memory `Storage` for seeding, the export job and the download dependency."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put(self, key: str, data: bytes, *, content_type: str) -> None:
        self.objects[key] = data

    def get(self, key: str) -> bytes:
        return self.objects[key]

    def delete(self, key: str) -> None:
        self.objects.pop(key, None)

    def usage_bytes(self) -> int:
        return sum(len(value) for value in self.objects.values())


@dataclass
class World:
    url: str
    marker: str
    a_org: UUID
    b_org: UUID
    storage: MemoryStorage
    conn: psycopg.Connection[tuple[object, ...]]
    ids: dict[str, UUID] = field(default_factory=dict)  # family -> one of A's ids
    a_ids: set[str] = field(default_factory=set)  # every id A owns, in any table
    own: dict[str, str] = field(default_factory=dict)  # family -> a record B itself owns


def _marked(marker: str) -> None:
    """Put the marker in every free-text field the demo tenant seeds (codes stay valid)."""
    tag = f" {marker}"
    data.ORG_NAME += tag
    data.UNITS = tuple((code, name + tag, street + tag) for code, name, street in data.UNITS)
    data.DEPARTMENTS = tuple((code, name + tag) for code, name in data.DEPARTMENTS)
    data.LEDGER_ACCOUNTS = tuple((code, name + tag) for code, name in data.LEDGER_ACCOUNTS)
    data.PROJECTS = tuple(
        (name + tag, AMOUNT + "00" if index == 0 else amount, unit)
        for index, (name, amount, unit) in enumerate(data.PROJECTS)
    )
    data.VENDORS = tuple((name + tag, state) for name, state in data.VENDORS)
    data.REQUISITIONS = {
        key: (title + tag, project, quantity, price, typed + tag if typed else None)
        for key, (title, project, quantity, price, typed) in data.REQUISITIONS.items()
    }


def _tables_with_org(conn: psycopg.Connection[tuple[object, ...]]) -> list[tuple[str, bool]]:
    rows = conn.execute(
        "SELECT c.table_name, EXISTS (SELECT 1 FROM information_schema.columns i "
        "WHERE i.table_schema='public' AND i.table_name=c.table_name AND i.column_name='id') "
        "FROM information_schema.columns c JOIN information_schema.tables t "
        "ON t.table_schema=c.table_schema AND t.table_name=c.table_name AND t.table_type='BASE TABLE' "
        "WHERE c.table_schema='public' AND c.column_name='org_id' ORDER BY 1"
    ).fetchall()
    return [(str(name), bool(has_id)) for name, has_id in rows]


def org_digest(world: World) -> dict[str, str]:
    """An md5 of every row of every org_id table that belongs to A (item 5: nothing changed)."""
    digests = {}
    for table, _ in _tables_with_org(world.conn):
        query = sql.SQL(
            "SELECT md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) "
            "FROM {} t WHERE org_id = %s"
        ).format(sql.Identifier(table))
        digests[table] = str(world.conn.execute(query, (world.a_org,)).fetchone()[0])  # type: ignore[index]
    return digests


def collect_a_ids(world: World) -> set[str]:
    found: set[str] = set()
    for table, has_id in _tables_with_org(world.conn):
        if not has_id:
            continue
        query = sql.SQL("SELECT id::text FROM {} WHERE org_id = %s").format(sql.Identifier(table))
        found.update(str(row[0]) for row in world.conn.execute(query, (world.a_org,)).fetchall())
    # A's people are identities, which carry no org_id: they are reached through membership.
    found.update(
        str(row[0])
        for row in world.conn.execute(
            "SELECT identity_id::text FROM identity_membership WHERE org_id = %s", (world.a_org,)
        ).fetchall()
    )
    return found


@contextmanager
def build_world(template: tuple[str, str], mp: pytest.MonkeyPatch) -> Iterator[World]:
    """Clone the migrated template, seed A and B once, route the real app at the clone."""
    from flo.api.health import app
    from flo.kernel.logging import correlation_context

    url, name = template
    clone = f"flo_sweep_{uuid4().hex}"
    params = conninfo_to_dict(url)
    with psycopg.connect(url, autocommit=True) as admin:
        admin.execute(
            sql.SQL("CREATE DATABASE {} TEMPLATE {}").format(
                sql.Identifier(clone), sql.Identifier(name)
            )
        )
    params["dbname"] = clone
    clone_url = make_conninfo(**params)
    marker = "ZZA-" + secrets.token_hex(4)
    storage = MemoryStorage()
    mp.setenv("DATABASE_URL", clone_url)
    mp.setenv("MFA_ENCRYPTION_KEY", "A" * 43)
    mp.setenv("FLO_IDENTITY_ARGON2_TIME_COST", "1")
    mp.setenv("FLO_IDENTITY_ARGON2_MEMORY_COST_KIB", "8192")
    mp.setenv("ORIGIN_SHARED_SECRET", ORIGIN_SECRET)
    mp.setenv("FLO_AI_ASSISTANTS_ENABLED", "true")
    mp.setattr(data, "ORG_NAME", data.ORG_NAME)  # restored on teardown
    for attribute in (
        "UNITS",
        "DEPARTMENTS",
        "LEDGER_ACCOUNTS",
        "PROJECTS",
        "VENDORS",
        "REQUISITIONS",
    ):
        mp.setattr(data, attribute, getattr(data, attribute))
    _marked(marker)
    app.dependency_overrides[get_collaboration_storage] = lambda: storage
    app.dependency_overrides[get_import_storage] = lambda: storage
    app.middleware_stack = None
    conn = psycopg.connect(clone_url, autocommit=True)
    try:
        with correlation_context("cross-tenant-sweep"):
            seeded = demo.seed(conn, settings(conn), storage, password=PASSWORD, org_code="DEMO")  # type: ignore[arg-type]
            b = create(conn, "SECOND", B_EMAIL)
        world = World(clone_url, marker, seeded["org_id"], b.org_id, storage, conn)  # type: ignore[arg-type]
        _connect_assistants(world)
        yield world
    finally:
        conn.close()
        _SESSIONS.clear()
        app.dependency_overrides.clear()
        app.middleware_stack = None
        with psycopg.connect(url, autocommit=True) as admin:
            admin.execute(sql.SQL("DROP DATABASE {} WITH (FORCE)").format(sql.Identifier(clone)))


def _connect_assistants(world: World) -> None:
    """Assistants on for both, and one connected for each administrator: connecting for real
    needs a client document from outside."""
    world.conn.execute("UPDATE organization_code SET ai_assistants = true")
    for org, email, name in (
        (world.a_org, A_EMAIL, f"Assistant {world.marker}"),
        (world.b_org, B_EMAIL, "Assistant B"),
    ):
        world.conn.execute(
            "WITH c AS (INSERT INTO assistant_connection (id, org_id, identity_id, client_id, "
            "client_name, created_at, connected_at) SELECT gen_random_uuid(), %s, i.id, "
            "'https://assistant.example/' || lower(split_part(%s, ' ', 2)), %s, now(), now() "
            "FROM identity i WHERE i.email = %s RETURNING id) "
            "INSERT INTO assistant_token (token_hash, connection_id, kind, created_at, expires_at) "
            "SELECT id::text, id, 'refresh', now(), now() + interval '30 days' FROM c",
            (org, name, name, email),
        )


def browser(app: object) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),  # type: ignore[arg-type]
        base_url="https://testserver",
        headers={"X-FLO-Origin-Secret": ORIGIN_SECRET},
    )


_SESSIONS: dict[str, httpx.AsyncClient] = {}


async def sign_in(app: object, email: str) -> httpx.AsyncClient:
    """One signed-in client per tenant (MFA is enrolled at the first sign-in only)."""
    if email not in _SESSIONS:
        client = browser(app)
        await login(client, email)
        _SESSIONS[email] = client
    return _SESSIONS[email]


def write_headers(client: httpx.AsyncClient, **extra: str) -> dict[str, str]:
    return {
        CSRF_HEADER_NAME: client.cookies[CSRF_COOKIE_NAME],
        "Idempotency-Key": uuid4().hex,
        **extra,
    }


# family -> a query returning one of A's ids (as text). `%s` is A's org id.
FAMILY_SQL = {
    "org_unit": "SELECT id FROM org_unit WHERE org_id=%s ORDER BY code LIMIT 1",
    "org_address": "SELECT id FROM org_address WHERE org_id=%s LIMIT 1",
    "project": "SELECT id FROM project WHERE org_id=%s ORDER BY created_at LIMIT 1",
    "requisition": "SELECT id FROM requisition WHERE org_id=%s ORDER BY created_at LIMIT 1",
    "requisition_line": "SELECT id FROM requisition_line WHERE org_id=%s LIMIT 1",
    "purchase_order": "SELECT id FROM purchase_order WHERE org_id=%s ORDER BY (status='issued') DESC, created_at LIMIT 1",
    "rfq": "SELECT id FROM rfq r WHERE org_id=%s ORDER BY EXISTS (SELECT 1 FROM award a WHERE a.rfq_id=r.id) DESC, created_at LIMIT 1",
    "rfq_line": "SELECT id FROM rfq_line WHERE org_id=%s LIMIT 1",
    "bid": "SELECT id FROM bid WHERE org_id=%s LIMIT 1",
    "award": "SELECT id FROM award WHERE org_id=%s LIMIT 1",
    "vendor": "SELECT id FROM vendor WHERE org_id=%s ORDER BY created_at LIMIT 1",
    # children of the one vendor `ids["vendor"]` names: a child of another vendor would 404 for A too
    "vendor_contact": "SELECT c.id FROM vendor_contact c WHERE c.org_id=%s AND c.vendor_id=("
    "SELECT v.id FROM vendor v WHERE v.org_id=c.org_id ORDER BY v.created_at LIMIT 1) LIMIT 1",
    "vendor_change": "SELECT c.id FROM vendor_change c WHERE c.org_id=%s AND c.vendor_id=("
    "SELECT v.id FROM vendor v WHERE v.org_id=c.org_id ORDER BY v.created_at LIMIT 1) LIMIT 1",
    "amended_requisition": "SELECT requisition_id FROM requisition_revision "
    "WHERE org_id=%s AND kind='amendment' AND status='draft' LIMIT 1",
    "amendment_revision": "SELECT revision_no FROM requisition_revision "
    "WHERE org_id=%s AND kind='amendment' AND status='draft' LIMIT 1",
    "onboarding_vendor": "SELECT vendor_id FROM vendor_onboarding WHERE org_id=%s LIMIT 1",
    "po_attachment": "SELECT a.id FROM attachment a WHERE a.org_id=%s AND a.document_id=("
    "SELECT p.id FROM purchase_order p WHERE p.org_id=a.org_id "
    "ORDER BY (p.status='issued') DESC, p.created_at LIMIT 1) LIMIT 1",
    "rfq_template": "SELECT id FROM master_record WHERE org_id=%s AND kind='rfq_requirement_template' LIMIT 1",
    "catalogue_item": "SELECT id FROM catalogue_item WHERE org_id=%s LIMIT 1",
    "fixed_asset": "SELECT id FROM fixed_asset WHERE org_id=%s LIMIT 1",
    "attachment": "SELECT id FROM attachment WHERE org_id=%s LIMIT 1",
    "master_record": "SELECT id FROM master_record WHERE org_id=%s LIMIT 1",
    "fiscal_period": "SELECT id FROM fiscal_period WHERE org_id=%s ORDER BY 1 LIMIT 1",
    "workflow_definition": "SELECT id FROM workflow_definition WHERE org_id=%s LIMIT 1",
    "approval_instance": "SELECT id FROM approval_instance WHERE org_id=%s LIMIT 1",
    "approval_task": "SELECT id FROM approval_task WHERE org_id=%s LIMIT 1",
    "notification": "SELECT n.id FROM notification n JOIN identity i ON i.id=n.recipient_id "
    "WHERE n.org_id=%s AND n.in_app AND i.email='" + A_EMAIL + "' LIMIT 1",
    "role": "SELECT id FROM role WHERE org_id=%s LIMIT 1",
    "user_role": "SELECT id FROM user_role WHERE org_id=%s LIMIT 1",
    "identity": "SELECT m.identity_id FROM identity_membership m JOIN identity i ON i.id=m.identity_id "
    "WHERE m.org_id=%s AND i.email <> '" + A_EMAIL + "' ORDER BY i.email LIMIT 1",
    "assistant_connection": "SELECT id FROM assistant_connection WHERE org_id=%s LIMIT 1",
    "auth_session": "SELECT id FROM auth_session WHERE org_id=%s LIMIT 1",
    "approval_delegation": "SELECT id FROM approval_delegation WHERE org_id=%s LIMIT 1",
    "budget_change_request": "SELECT id FROM budget_change_request WHERE org_id=%s LIMIT 1",
    "manual_actual": "SELECT id FROM manual_actual WHERE org_id=%s LIMIT 1",
    "custom_field_definition": "SELECT id FROM custom_field_definition WHERE org_id=%s LIMIT 1",
    "label_group": "SELECT id FROM label_group WHERE org_id=%s LIMIT 1",
    "label_tag": "SELECT id FROM label_tag WHERE org_id=%s LIMIT 1",
    "note": "SELECT id FROM note WHERE org_id=%s LIMIT 1",
    "project_phase": "SELECT id FROM project_phase WHERE org_id=%s LIMIT 1",
    "project_milestone": "SELECT id FROM project_milestone WHERE org_id=%s LIMIT 1",
    "project_risk": "SELECT id FROM project_risk WHERE org_id=%s LIMIT 1",
    "shared_view": "SELECT id FROM shared_view WHERE org_id=%s LIMIT 1",
    "report_export": "SELECT id FROM report_export WHERE org_id=%s LIMIT 1",
    "tenant_export": "SELECT id FROM tenant_export WHERE org_id=%s LIMIT 1",
    "warehouse": "SELECT id FROM warehouse WHERE org_id=%s LIMIT 1",
    "warehouse_location": "SELECT id FROM warehouse_location WHERE org_id=%s LIMIT 1",
    "stock_count": "SELECT id FROM stock_count WHERE org_id=%s LIMIT 1",
    "stock_movement": "SELECT id FROM stock_movement WHERE org_id=%s LIMIT 1",
    "email_suppression": "SELECT id FROM email_suppression WHERE org_id=%s LIMIT 1",
    "import_batch": "SELECT id FROM import_batch WHERE org_id=%s LIMIT 1",
    "invitation": "SELECT id FROM invitation WHERE org_id=%s LIMIT 1",
    "rfq_requirement": "SELECT id FROM rfq_requirement WHERE org_id=%s LIMIT 1",
    "vendor_document": "SELECT id FROM vendor_document WHERE org_id=%s LIMIT 1",
    "vendor_score": "SELECT id FROM vendor_score WHERE org_id=%s LIMIT 1",
    "vendor_score_dispute": "SELECT id FROM vendor_score_dispute WHERE org_id=%s LIMIT 1",
    "attachment_version": "SELECT id FROM attachment_version WHERE org_id=%s LIMIT 1",
    "reconcile_run": "SELECT id FROM reconcile_run WHERE org_id=%s LIMIT 1",
    "vendor_questionnaire": "SELECT id FROM vendor_questionnaire_version WHERE org_id=%s ORDER BY number DESC LIMIT 1",
    "vendor_question": "SELECT q.key FROM vendor_question q WHERE q.org_id=%s AND q.version_id=("
    "SELECT v.id FROM vendor_questionnaire_version v WHERE v.org_id=q.org_id "
    "ORDER BY v.number DESC LIMIT 1) LIMIT 1",
}


def load_ids(world: World) -> None:
    for family, query in FAMILY_SQL.items():
        try:
            found = world.conn.execute(query, (world.a_org,)).fetchone()
        except psycopg.Error as exc:
            raise AssertionError(f"family {family}: {exc}") from exc
        if found is not None:
            world.ids[family] = found[0]  # type: ignore[assignment]
    world.a_ids = collect_a_ids(world)


def person(world: World, local: str) -> str:
    row = world.conn.execute(
        "SELECT id FROM identity WHERE email=%s", (f"{local}@example.com",)
    ).fetchone()
    assert row is not None
    return str(row[0])


async def seed_extra(app: object, world: World) -> list[str]:
    """Give A at least one row of every family that has an id route, through A's own session.

    Returns what could not be seeded, by step name (the test lists each with a reason)."""

    a = await sign_in(app, A_EMAIL)
    ids = {k: str(v) for k, v in world.ids.items()}
    unit, project, requisition = ids["org_unit"], ids["project"], ids["requisition"]
    requester = person(world, "demo.requester")
    marker = world.marker
    failed: list[str] = []

    async def step(
        name: str,
        method: str,
        path: str,
        body: object = None,
        if_match: str | None = None,
        **kw: object,
    ) -> dict | None:
        response = await a.request(
            method,
            path,
            json=body,
            headers=write_headers(a, **({"If-Match": if_match} if if_match else {})),
            **kw,  # type: ignore[arg-type]
        )
        if response.status_code >= 300:
            failed.append(f"{name}: {response.status_code} {response.text[-600:]}")
            return None
        return response.json() if response.content else {}

    await step(
        "custom_field",
        "POST",
        "/api/v1/custom-fields",
        {
            "document_type": "project",
            "key": "sweep_zone",
            "field_type": "text",
            "label": f"Zone {marker}",
            "help_text": f"Help {marker}",
        },
    )
    group = await step(
        "label_group",
        "POST",
        "/api/v1/label-groups",
        {
            "name": f"Group {marker}",
            "selection": "single",
            "document_types": ["project"],
            "reportable": True,  # a breakdown axis: A must read figures through it
        },
    )
    if group:
        await step(
            "label_tag",
            "POST",
            f"/api/v1/label-groups/{group['id']}/tags",
            {"name": f"Tag {marker}"},
        )
    await step(
        "note",
        "POST",
        f"/api/v1/documents/requisition/{requisition}/notes",
        {"body": f"Note {marker}", "visibility": "internal"},
    )
    await step(
        "project_phase", "POST", f"/api/v1/projects/{project}/phases", {"name": f"Phase {marker}"}
    )
    await step(
        "project_milestone",
        "POST",
        f"/api/v1/projects/{project}/milestones",
        {"name": f"Milestone {marker}", "due_date": "2027-01-15"},
    )
    await step(
        "project_risk",
        "POST",
        f"/api/v1/projects/{project}/risks",
        {"title": f"Risk {marker}", "likelihood": 2, "impact": 3, "owner_id": requester},
    )
    for document_type in ("manual_actual",):
        flow = await step(
            f"workflow_{document_type}",
            "POST",
            "/api/v1/workflows",
            {
                "document_type": document_type,
                "name": f"Sweep {document_type}",
                "scope_type": "bu",
                "scope_id": unit,
            },
        )
        if flow:
            await step(
                f"version_{document_type}",
                "POST",
                f"/api/v1/workflows/{flow['id']}/versions",
                {
                    "graph": {
                        "nodes": [
                            {"id": "start", "kind": "start"},
                            {
                                "id": "one",
                                "kind": "approval",
                                "name": "Approval",
                                "approvers": {
                                    "type": "users",
                                    "user_ids": [person(world, "demo.admin")],
                                },
                                "mode": "any",
                            },
                            {"id": "end", "kind": "end"},
                        ],
                        "edges": [{"from": "start", "to": "one"}, {"from": "one", "to": "end"}],
                    }
                },
            )
            await step(
                f"publish_{document_type}",
                "POST",
                f"/api/v1/workflows/{flow['id']}/versions/1/publish",
                {"acknowledge_warnings": True},
            )
    # SQL: the only eligible approver of a budget change is its own requester (separation of duties).
    world.conn.execute(
        "INSERT INTO budget_change_request (id, org_id, kind, project_id, payload, amount, currency, "
        "requested_by, idempotency_key, status) VALUES (gen_random_uuid(), %s, 'adjustment', %s, "
        "jsonb_build_object('reason', %s::text), 10, 'USD', %s, %s, 'pending')",
        (world.a_org, project, f"Adjustment {marker}", person(world, "demo.admin"), uuid4().hex),
    )
    # SQL: the service refuses a delegate who does not hold every document type's approval rights.
    world.conn.execute(
        "INSERT INTO approval_delegation (id, org_id, delegator_id, delegate_id, starts_at, ends_at, reason) "
        "VALUES (gen_random_uuid(), %s, %s, %s, now(), now() + interval '30 days', %s)",
        (world.a_org, person(world, "demo.admin"), requester, f"Away {marker}"),
    )
    await step(
        "invitation",
        "POST",
        "/api/v1/invitations",
        {
            "email": "sweep.invitee@example.com",
            "full_name": f"Invitee {marker}",
            "role_code": "executive-viewer",
            "scope_type": "org",
        },
    )
    await step(
        "shared_view",
        "POST",
        "/api/v1/reporting/shared-views",
        {"name": f"View {marker}", "grain": "month", "period": "fiscal_year"},
    )
    warehouse = await step(
        "warehouse",
        "POST",
        "/api/v1/warehouses",
        {
            "unit_id": unit,
            "code": "WH1",
            "name": f"Warehouse {marker}",
            "locations": [{"code": "L1", "name": f"Bin {marker}"}],
        },
    )
    questionnaire = await step("questionnaire", "POST", "/api/v1/admin/vendor-questionnaires")
    if questionnaire:
        await step(
            "question",
            "POST",
            f"/api/v1/admin/vendor-questionnaires/{questionnaire['id']}/questions",
            {"key": "sweep_q", "prompt": f"Question {marker}", "type": "text", "weight": 1},
        )
    vendor = ids["vendor"]
    score = await step(
        "vendor_score",
        "POST",
        f"/api/v1/vendors/{vendor}/scores",
        {
            "category": "delivery",
            "score": 4,
            "period": "2026-03-01",
            "source_ref": f"ref {marker}",
            "rationale": f"Why {marker}",
        },
    )
    if score:
        await step(
            "score_dispute",
            "POST",
            f"/api/v1/vendors/{vendor}/scores/{score['id']}/disputes",
            {"reason": f"Dispute {marker}"},
        )
    await step(
        "manual_actual",
        "POST",
        f"/api/v1/projects/{project}/budget/actuals",
        data={
            "payload": json.dumps(
                {
                    "amount": "5.0000",
                    "currency": "USD",
                    "effective_date": "2026-03-15",
                    "reason": f"Actual {marker}",
                }
            )
        },
        files={"file": ("invoice.txt", f"Invoice {marker}".encode(), "text/plain")},
    )
    if warehouse:
        item = ids.get("catalogue_item")
        await step(
            "stock_receipt",
            "POST",
            f"/api/v1/warehouses/{warehouse['id']}/stock/receipts",
            {
                "item_id": item,
                "quantity": "5",
                "unit_cost": "2.5",
                "currency": "USD",
                "reason": f"Receipt {marker}",
            },
        )
    issued = world.conn.execute(
        "SELECT id FROM purchase_order WHERE org_id=%s AND status='issued' LIMIT 1", (world.a_org,)
    ).fetchone()
    issued_po = issued[0] if issued else ids["purchase_order"]
    await step(
        "po_change",
        "POST",
        f"/api/v1/purchase-orders/{issued_po}/changes",
        {"reason": f"Change {marker}"},
    )
    # SQL where no request creates the row: a provider webhook, an upload, a draft RFQ, a document.
    world.conn.execute(
        "INSERT INTO email_suppression (id, org_id, email_normalised, reason) "
        "VALUES (gen_random_uuid(), %s, %s, 'bounced')",
        (world.a_org, f"{marker.lower()}@example.test"),
    )
    templates = (await a.get("/api/v1/imports/templates")).json()
    name = (templates[0] if isinstance(templates, list) else templates["rows"][0])["name"]
    template_file = await a.get(f"/api/v1/imports/templates/{name}/file")
    await step(
        "import_batch",
        "POST",
        "/api/v1/imports",
        data={"template": name},
        files={"file": ("sweep.csv", template_file.content, "text/csv")},
    )
    world.conn.execute(
        "INSERT INTO rfq_requirement (id, org_id, rfq_id, position, text) "
        "VALUES (gen_random_uuid(), %s, %s, 1, %s)",
        (world.a_org, ids["rfq"], f"Requirement {marker}"),
    )
    world.conn.execute(
        "INSERT INTO vendor_document (id, org_id, vendor_id, type_code, attachment_id, attachment_version_id) "
        "SELECT gen_random_uuid(), org_id, %s, 'insurance', attachment_id, id FROM attachment_version "
        "WHERE org_id=%s LIMIT 1",
        (vendor, world.a_org),
    )
    if warehouse:
        await step(
            "stock_count",
            "POST",
            f"/api/v1/warehouses/{warehouse['id']}/stock/counts",
            {
                "item_id": ids.get("catalogue_item"),
                "counted_quantity": "4",
                "reason": f"Count {marker}",
            },
        )
    await step("report_export", "POST", "/api/v1/reporting/exports", {"format": "html"})
    await step("tenant_export", "POST", "/api/v1/organization/export", None)
    # finished, with a part, so B's probe of A's part is refused by tenancy and not by "not ready"
    world.conn.execute(
        "UPDATE tenant_export SET status='done', finished_at=now(), expires_at=now() + interval '7 days' "
        "WHERE org_id=%s",
        (world.a_org,),
    )
    world.conn.execute(
        "INSERT INTO tenant_export_part (org_id, export_id, n, file_name, storage_key, size_bytes, sha256) "
        "SELECT org_id, id, 1, 'data-1.zip', gen_random_uuid()::text, 1, repeat('0', 64) "
        "FROM tenant_export WHERE org_id=%s",
        (world.a_org,),
    )
    # children the writes below need, owned by the parent the sweep maps: A's administrator must reach them
    world.conn.execute(
        "INSERT INTO notification (org_id, id, recipient_id, event, link, idempotency_key, in_app, email) "
        "SELECT %s, gen_random_uuid(), id, 'approval.outcome', '/x', 'sweep-' || %s, true, false "
        "FROM identity WHERE email=%s",
        (world.a_org, marker, A_EMAIL),
    )
    world.conn.execute(  # SQL: the nightly job alone writes a reconcile run
        "INSERT INTO reconcile_run (id, org_id, started_at, finished_at, projects_checked, drift_rows, status) "
        "VALUES (gen_random_uuid(), %s, now(), now(), 0, 0, 'ok')",
        (world.a_org,),
    )
    # a unique vendor identifier A holds, so the duplicate check has something to find
    await step(
        "identifier_type",
        "POST",
        "/api/v1/master/vendor_identifier_type",
        {"code": "ZZD", "name": f"Identifier {marker}", "attributes": {"unique": True}},
    )
    await step(
        "identified_vendor",
        "POST",
        "/api/v1/vendors",
        {
            "trading_name": f"Identified {marker}",
            "legal_name": f"Identified Ltd {marker}",
            "availability": "global",
            "identifiers": {"ZZD": "ZZADUP1"},
        },
    )
    await step(
        "rfq_template",
        "POST",
        "/api/v1/master/rfq_requirement_template",
        {
            "code": "ZAT",
            "name": f"Template {marker}",
            "attributes": {"requirements": [f"Req {marker}"]},
        },
    )
    await step(
        "po_attachment",
        "POST",
        f"/api/v1/documents/purchase_order/{world.ids['purchase_order']}/attachments",
        files={"file": (f"{marker}.pdf", b"%PDF-1.4 sweep", "application/pdf")},
    )
    sourcing = world.conn.execute(
        "SELECT id, version FROM requisition WHERE org_id=%s AND status='sourcing_in_progress' LIMIT 1",
        (world.a_org,),
    ).fetchone()
    if sourcing is None:
        failed.append("amendment: A has no requisition in sourcing to amend")
    else:
        await step(
            "amendment",
            "POST",
            f"/api/v1/requisitions/{sourcing[0]}/amendments",
            if_match=f'"{sourcing[1]}"',
        )
    base = "/api/v1/admin/vendor-questionnaires"
    questionnaire = await step("questionnaire", "POST", base)
    if questionnaire:
        await step(
            "question",
            "POST",
            f"{base}/{questionnaire['id']}/questions",
            {"key": "a_q", "prompt": f"Question {marker}", "type": "text", "weight": 100},
        )
        await step("publish_questionnaire", "POST", f"{base}/{questionnaire['id']}/publish")
    await step(
        "onboarding",
        "POST",
        "/api/v1/vendors/onboarding-requests",
        {
            "trading_name": f"Onboard {marker}",
            "legal_name": f"Onboard Ltd {marker}",
            "availability": "global",
        },
    )
    return failed


async def seed_b(app: object, world: World) -> list[str]:
    """B's own unit and published questionnaire, so a reference check is the only thing that can 404."""
    b = await sign_in(app, B_EMAIL)
    failed: list[str] = []

    async def step(path: str, body: object = None) -> dict[str, Any]:
        response = await b.post(path, json=body, headers=write_headers(b))
        if response.status_code >= 300:
            failed.append(f"B {path}: {response.status_code} {response.text[-300:]}")
            return {}
        return response.json()  # type: ignore[no-any-return]

    unit = await step("/api/v1/org/units", {"code": "ZB1", "name": "B unit", "kind": "bu"})
    world.own["org_unit"] = unit.get("id", "")
    world.own["identity"] = str(
        world.conn.execute(
            "SELECT identity_id FROM identity_membership WHERE org_id=%s LIMIT 1", (world.b_org,)
        ).fetchone()[0]  # type: ignore[index]
    )
    await step("/api/v1/master/department", {"code": "ZBD", "name": "B department"})
    world.own["department_code"] = "ZBD"
    await step(
        "/api/v1/master/ledger_account",
        {"code": "ZBL", "name": "B ledger account", "attributes": {"account_type": "expense"}},
    )
    world.own["ledger_account_code"] = "ZBL"
    await step(  # B's own type, so B's duplicate check is answered, and finds nothing of A's
        "/api/v1/master/vendor_identifier_type",
        {"code": "ZZD", "name": "B identifier", "attributes": {"unique": True}},
    )
    group = await step(  # B's own breakdown axis, so its breakdown is answered, and holds nothing
        "/api/v1/label-groups",
        {
            "name": "B dimension",
            "selection": "single",
            "document_types": ["project"],
            "reportable": True,
        },
    )
    world.own["dimension"] = group.get("id", "")
    base = "/api/v1/admin/vendor-questionnaires"
    questionnaire = await step(base)
    if questionnaire:
        await step(
            f"{base}/{questionnaire['id']}/questions",
            {"key": "b_q", "prompt": "B question", "type": "text", "weight": 100},
        )
        await step(f"{base}/{questionnaire['id']}/publish")
    return failed
