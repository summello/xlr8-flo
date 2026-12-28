"""TEN-010, ACC-004, SEC-008 (E19-S01): tenant B against every route of the real app, as tenant A's ids.

One module-scoped world (A = the demo tenant with a marker in every free-text field, B = empty).
The sweep is driven by the app's own route table, so a route nobody mapped fails by name.
"""
# ruff: noqa: E501 -- SQL and one-line assertions read better unwrapped

from __future__ import annotations

import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any
from uuid import UUID

import pytest
from fastapi import Depends

from flo.api.health import app
from flo.api.org import Connection
from flo.kernel.authz import require_member
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity import IdentityId
from flo.kernel.throttle import EMAIL_WEBHOOK, EXPORTS, IMPORTS, UPLOADS
from tests.isolation import sweep_run as run
from tests.isolation import sweep_world as sw
from tests.isolation.sweep_engine import ID_FAMILY, route_table, untyped_fields, uuid_fields

PLANT = "/api/v1/_plant"
Member = Annotated[IdentityId, Depends(require_member())]


@pytest.fixture(scope="module")
def world(migrated_template):  # type: ignore[no-untyped-def]
    patch = pytest.MonkeyPatch()
    try:
        # The sweep makes far more export and upload calls per minute than a person; it
        # checks isolation, not abuse limits (those: tests/security/test_throttle.py).
        for window in (IMPORTS, EXPORTS, UPLOADS, EMAIL_WEBHOOK):
            patch.setattr(window, "limit", 10**9)
            patch.setattr(window, "windows", {})
        with sw.build_world(migrated_template, patch) as built:
            sw.load_ids(built)
            failed = asyncio.run(sw.seed_extra(app, built))
            assert not failed, failed
            failed_b = asyncio.run(sw.seed_b(app, built))
            assert not failed_b, failed_b
            sw.load_ids(built)
            run.run_jobs(built)  # A's seeded background export becomes a file
            run.refresh_summaries(built)
            yield built
    finally:
        patch.undo()


def clients(world: sw.World) -> tuple[Any, Any]:
    async def both() -> tuple[Any, Any]:
        return await sw.sign_in(app, sw.A_EMAIL), await sw.sign_in(app, sw.B_EMAIL)

    return asyncio.run(both())


def test_route_table_is_not_empty():
    assert len(route_table(app)) >= 380, "an empty or truncated walk must not pass"


def test_every_swept_get_by_id_answers_200_for_a(world):  # type: ignore[no-untyped-def]
    a, _ = clients(world)
    failures = asyncio.run(run.a_reads(app, world, a, route_table(app)))
    assert not failures, "\n".join(failures)


def test_b_reads_and_writes_every_route_with_a_ids_and_changes_nothing(world):  # type: ignore[no-untyped-def]
    a, b = clients(world)
    # not vacuous: A's own duplicate check finds A's vendor by the identifier B also sends
    check = run.BODY_OVERRIDES["POST /api/v1/vendors/duplicate-check"]
    mine = asyncio.run(
        a.post("/api/v1/vendors/duplicate-check", json=check, headers=sw.write_headers(a))
    )
    assert mine.status_code == 200 and world.marker in mine.text, mine.text
    # B's own funding write only succeeds with B's budget pool turned on
    world.conn.execute(
        "INSERT INTO org_setting (id, org_id, key, value, updated_by) "
        "SELECT gen_random_uuid(), %s, 'budget.pool_enforced', 'true', id FROM identity WHERE email=%s",
        (world.b_org, sw.B_EMAIL),
    )
    before = sw.org_digest(world)
    failures = asyncio.run(run.sweep_routes(app, world, b, route_table(app)))
    # and off again: later tests allocate as B without funding a pool
    world.conn.execute(
        "DELETE FROM org_setting WHERE org_id=%s AND key='budget.pool_enforced'", (world.b_org,)
    )
    assert not failures, "\n".join(failures)
    assert sw.org_digest(world) == before, "B's requests changed a row of A's"
    for table in (
        "project",
        "requisition",
        "purchase_order",
        "rfq",
        "vendor",
        "warehouse",
    ):
        count = world.conn.execute(
            f"SELECT count(*) FROM {table} WHERE org_id=%s",
            (world.b_org,),  # noqa: S608
        ).fetchone()
        assert count == (0,), f"B owns {table} rows, so B's aggregates are not a clean zero"


def test_search_lists_and_exports_hold_nothing_of_a(world):  # type: ignore[no-untyped-def]
    a, b = clients(world)
    failures = asyncio.run(run.search_and_exports(app, world, a, b))
    failures += asyncio.run(run.background_exports(world, a, b))
    failures += asyncio.run(run.aggregates_are_zero(world, a, b))
    assert not failures, "\n".join(failures)


def test_body_and_query_ids_on_routes_with_a_path_id_hold_nothing_of_a(world):  # type: ignore[no-untyped-def]
    _, b = clients(world)
    # after the zero-aggregate checks: B has no business records until here
    before = sw.org_digest(world)
    failed = asyncio.run(run.seed_own_parents(app, world, b))
    assert not failed, failed
    failures = asyncio.run(run.sweep_nested(app, world, b, route_table(app)))
    assert not failures, "\n".join(failures)
    assert sw.org_digest(world) == before, "B's requests changed a row of A's"


# --- plants: each violation must fail the sweep -------------------------------------------------
#
# E19-S12: on an application connection the database itself now hides the other tenant's rows, so a
# missing filter no longer leaks there (test_restricted_login.py proves that). These plants read
# through `world.conn`, the test's own login, to show the sweep still sees a response that leaks.


@contextmanager
def planted(routes: dict[str, Any]) -> Iterator[None]:
    added = []
    for path, endpoint in routes.items():
        app.add_api_route(path, endpoint, methods=["GET"], include_in_schema=True)
        added.append(app.router.routes[-1])
    app.openapi_schema = None
    ID_FAMILY[f"{PLANT}/units"] = "org_unit"
    ID_FAMILY[f"{PLANT}/forbidden"] = "org_unit"
    ID_FAMILY[f"{PLANT}/projects"] = "project"
    try:
        yield
    finally:
        for route in added:
            app.router.routes.remove(route)
        ID_FAMILY.pop(f"{PLANT}/units", None)
        ID_FAMILY.pop(f"{PLANT}/forbidden", None)
        ID_FAMILY.pop(f"{PLANT}/projects", None)
        app.openapi_schema = None


def plant_sweep(world: sw.World) -> list[str]:
    _, b = clients(world)
    routes = [r for r in route_table(app) if r.path.startswith(PLANT)]
    assert routes, "the planted route is not in the route table"
    return asyncio.run(run.sweep_routes(app, world, b, routes))


def unit_by_id(connection: Connection, id: str):  # type: ignore[no-untyped-def]
    row = connection.execute("SELECT name FROM org_unit WHERE id=%s", (id,)).fetchone()
    return row


def test_plant_1_read_by_id_without_the_org_filter_fails_the_sweep(world):  # type: ignore[no-untyped-def]
    def read(id: str, _user: Member):  # type: ignore[no-untyped-def]
        row = unit_by_id(world.conn, id)  # no org_id in the WHERE
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return {"name": row[0]}

    with planted({f"{PLANT}/units/{{id}}": read}):
        failures = plant_sweep(world)
    assert any("_plant/units/{id}" in f and "expected 404" in f for f in failures), failures


def test_plant_1b_path_read_unscoped_behind_a_scoped_filter_fails_the_sweep(world):  # type: ignore[no-untyped-def]
    def read(id: str, _user: Member, bu_id: UUID | None = None):  # type: ignore[no-untyped-def]
        scoped = "SELECT 1 FROM org_unit WHERE id=%s AND org_id=%s"
        if bu_id is not None and not world.conn.execute(scoped, (bu_id, world.b_org)).fetchone():
            raise ProblemError(ErrorCode.NOT_FOUND)
        row = unit_by_id(world.conn, id)  # no org_id in the WHERE
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return {"name": row[0]}

    with planted({f"{PLANT}/units/{{id}}": read}):
        failures = plant_sweep(world)
    assert any("_plant/units/{id}" in f and "expected 404" in f for f in failures), failures


def test_plant_2_list_query_missing_the_scope_fails_the_sweep(world):  # type: ignore[no-untyped-def]
    def listing(_user: Member):  # type: ignore[no-untyped-def]
        return [r[0] for r in world.conn.execute("SELECT name FROM org_unit").fetchall()]

    with planted({f"{PLANT}/units": listing}):
        failures = plant_sweep(world)
    assert any("_plant/units" in f and "leaks" in f for f in failures), failures


def test_plant_2b_unscoped_list_with_a_scoped_filter_fails_the_sweep(world):  # type: ignore[no-untyped-def]
    def listing(_user: Member, bu_id: UUID | None = None):  # type: ignore[no-untyped-def]
        if bu_id is not None and unit_by_id(world.conn, str(bu_id)) is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return [
            r[0] for r in world.conn.execute("SELECT name FROM org_unit").fetchall()
        ]  # unscoped

    with planted({f"{PLANT}/filtered": listing}):
        failures = plant_sweep(world)
    assert any("_plant/filtered" in f and "no filter" in f and "leaks" in f for f in failures), (
        failures
    )


def test_plant_3_export_query_holding_another_tenants_rows_fails_the_check(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.kernel.tenancy.context import Scope
    from flo.modules.reporting import export

    read = export._read
    # the export's data query runs as A's organisation although B asked
    monkeypatch.setattr(
        export,
        "_read",
        lambda conn, scope, *rest, **kw: read(world.conn, Scope(world.a_org), *rest, **kw),
    )
    a, b = clients(world)
    failures = asyncio.run(run.search_and_exports(app, world, a, b))
    assert any("B's export leaks A's" in f for f in failures), failures


def test_plant_5_transfer_answering_403_for_a_foreign_project_fails_the_sweep(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.api import budget

    def target(project_id, connection):  # type: ignore[no-untyped-def]
        found = world.conn.execute("SELECT 1 FROM project WHERE id=%s", (project_id,)).fetchone()
        raise ProblemError(ErrorCode.FORBIDDEN if found else ErrorCode.NOT_FOUND)

    monkeypatch.setattr(budget, "project_target", target)
    _, b = clients(world)
    routes = [r for r in route_table(app) if r.key == "POST /api/v1/budget/transfers"]
    failures = asyncio.run(run.sweep_routes(app, world, b, routes))
    assert any("budget/transfers" in f and "403" in f for f in failures), failures


def test_plant_6_kpi_values_read_as_another_tenant_fail_the_aggregate_check(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.kernel.tenancy.context import Scope
    from flo.modules.reporting import service

    values = service.values
    monkeypatch.setattr(
        service,
        "values",
        lambda conn, scope, *rest, **kw: values(conn, Scope(world.a_org), *rest, **kw),
    )
    a, b = clients(world)
    failures = asyncio.run(run.aggregates_are_zero(world, a, b))
    assert any("B reads" in f and "kpis" in f for f in failures), failures


def test_plant_6b_breakdown_without_the_org_filter_fails_the_aggregate_check(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.modules.reporting import breakdown, service

    scoped = "p.org_id = %(org_id)s AND p.status"
    assert scoped in breakdown._BREAKDOWN
    unscoped = breakdown._BREAKDOWN.replace(scoped, "(p.org_id = %(org_id)s OR true) AND p.status")
    monkeypatch.setattr(breakdown, "_BREAKDOWN", unscoped)
    rows = breakdown.breakdown
    monkeypatch.setattr(service, "breakdown", lambda _, *rest, **kw: rows(world.conn, *rest, **kw))
    a, b = clients(world)
    failures = asyncio.run(run.aggregates_are_zero(world, a, b))
    assert any("breakdown: B reads" in f and ".allocated=" in f for f in failures), failures


def test_plant_6c_time_series_read_as_another_tenant_fails_the_aggregate_check(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.kernel.tenancy.context import Scope
    from flo.modules.reporting import service

    series = service.time_series
    monkeypatch.setattr(
        service,
        "time_series",
        lambda conn, scope, *rest, **kw: series(conn, Scope(world.a_org), *rest, **kw),
    )
    a, b = clients(world)
    failures = asyncio.run(run.aggregates_are_zero(world, a, b))
    assert any("time-series: B reads" in f and ".actual=" in f for f in failures), failures


def test_plant_7_read_all_without_the_org_filter_changes_a(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.modules.notifications import service

    def unscoped(conn, scope, user_id):  # type: ignore[no-untyped-def]
        marked = world.conn.execute("UPDATE notification SET read_at=now() WHERE read_at IS NULL")
        return service.MarkedRead(marked=marked.rowcount)

    monkeypatch.setattr(service, "mark_all_read", unscoped)
    _, b = clients(world)
    routes = [r for r in route_table(app) if r.key == "POST /api/v1/notifications/read-all"]
    before = sw.org_digest(world)
    failures = asyncio.run(run.sweep_routes(app, world, b, routes))
    assert not failures, failures
    assert sw.org_digest(world)["notification"] != before["notification"], "the plant was not seen"


def test_plant_8_child_read_by_id_alone_fails_the_sweep(world):  # type: ignore[no-untyped-def]
    def read(id: str, risk_id: str, _user: Member):  # type: ignore[no-untyped-def]
        row = world.conn.execute(
            "SELECT title FROM project_risk WHERE id=%s", (risk_id,)
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return {"title": row[0]}

    _, b = clients(world)
    if "project" not in world.own:  # run alone: the nested test has not seeded B yet
        assert not asyncio.run(run.seed_own_parents(app, world, b))
    with planted({f"{PLANT}/projects/{{id}}/risks/{{risk_id}}": read}):
        routes = [r for r in route_table(app) if r.path.startswith(PLANT)]
        failures = asyncio.run(run.sweep_nested(app, world, b, routes))
    assert any("A's child" in f and "expected 404" in f for f in failures), failures


def test_plant_9_an_unlisted_skip_and_a_stale_listing_fail_the_sweep(world, monkeypatch):  # type: ignore[no-untyped-def]
    _, b = clients(world)
    if "project" not in world.own:  # run alone: the nested test has not seeded B yet
        assert not asyncio.run(run.seed_own_parents(app, world, b))
    keys = {"PATCH /api/v1/assets/{id}", "PATCH /api/v1/projects/{id}"}
    routes = [r for r in route_table(app) if r.key in keys]
    monkeypatch.setattr(
        run, "NESTED_UNREACHED", {("PATCH /api/v1/projects/{id}", "owner_id"): "planted"}
    )
    failures = asyncio.run(run.sweep_nested(app, world, b, routes))
    assert any("assets" in f and "it is not listed" in f for f in failures), failures
    assert any("owner_id" in f and "drop the entry" in f for f in failures), failures


def test_plant_10_shared_view_filter_check_removed_fails_the_sweep(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.modules.reporting.shared_views import SharedViewService

    _, b = clients(world)
    if "project" not in world.own:  # run alone: the nested test has not seeded B yet
        assert not asyncio.run(run.seed_own_parents(app, world, b))
    monkeypatch.setattr(SharedViewService, "_check_filter", lambda *_: None)
    routes = [r for r in route_table(app) if "/reporting/shared-views" in r.path]
    failures = asyncio.run(run.sweep_routes(app, world, b, routes))
    failures += asyncio.run(run.sweep_nested(app, world, b, routes))
    for key in ("POST /api/v1/reporting/shared-views", "PUT /api/v1/reporting/shared-views/{id}"):
        for field in ("tag_ids", "no_value_ids"):
            label = f"{key} [{field}]"
            assert any(f.startswith(label) and "A's id answers 20" in f for f in failures), failures


def test_plant_11_vendor_change_units_unscoped_fails_the_sweep(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.modules.vendors.service import VendorService

    _, b = clients(world)
    if "project" not in world.own:  # run alone: the nested test has not seeded B yet
        assert not asyncio.run(run.seed_own_parents(app, world, b))
    monkeypatch.setattr(VendorService, "_check_units", lambda _self, unit_ids: unit_ids)
    routes = [r for r in route_table(app) if r.key == "POST /api/v1/vendors/{id}/changes"]
    failures = asyncio.run(run.sweep_nested(app, world, b, routes))
    assert any("[unit_ids]" in f and "A's id answers" in f for f in failures), failures


def test_plant_12_a_field_that_is_never_sent_fails_the_sweep(world, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.setattr(run, "carries", lambda *_: False)
    _, b = clients(world)
    routes = [r for r in route_table(app) if r.key == "POST /api/v1/budget/transfers"]
    failures = asyncio.run(run.sweep_routes(app, world, b, routes))
    assert any("never carried the field" in f for f in failures), failures


def test_plant_13_rfq_line_written_by_id_alone_fails_the_sweep(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.modules.sourcing.service import RfqService

    def unscoped(self, id, body):  # type: ignore[no-untyped-def]
        for line, text in (body.line_specifications or {}).items():
            sql = "UPDATE rfq_line SET specification=%s WHERE id=%s"  # no org_id, no rfq_id
            if world.conn.execute(sql, (text, line)).rowcount == 0:
                raise ProblemError(ErrorCode.NOT_FOUND)
        return {}, {}

    _, b = clients(world)
    if "project" not in world.own:  # run alone: the nested test has not seeded B yet
        assert not asyncio.run(run.seed_own_parents(app, world, b))
    monkeypatch.setattr(RfqService, "_apply_content", unscoped)
    routes = [r for r in route_table(app) if r.key == "PATCH /api/v1/sourcing/rfqs/{id}"]
    line = world.ids["rfq_line"]
    was = world.conn.execute("SELECT specification FROM rfq_line WHERE id=%s", (line,)).fetchone()
    before = sw.org_digest(world)
    try:
        failures = asyncio.run(run.sweep_nested(app, world, b, routes))
        assert sw.org_digest(world)["rfq_line"] != before["rfq_line"], "the plant was not seen"
    finally:
        world.conn.execute("UPDATE rfq_line SET specification=%s WHERE id=%s", (*was, line))
    assert any("[line_specifications]" in f and "A's id answers 200" in f for f in failures), (
        failures
    )


def test_plant_14_tag_lookups_without_the_org_filter_fail_the_sweep(world, monkeypatch):  # type: ignore[no-untyped-def]
    from flo.modules.customfields.models import LabelRepository

    def unscoped(self, table, fields, where, params):  # type: ignore[no-untyped-def]
        sql = f"SELECT {', '.join(fields)} FROM {table} WHERE true {where}"  # noqa: S608
        rows = world.conn.execute(sql, self.scoped_params(params)).fetchall()
        # a foreign row must be seen as applying to the document, or its own check hides the leak
        found = [dict(zip(fields, row, strict=True)) for row in rows]
        return [
            r | ({"document_types": ["requisition"]} if "document_types" in r else {})
            for r in found
        ]

    _, b = clients(world)
    if "project" not in world.own:  # run alone: the nested test has not seeded B yet
        assert not asyncio.run(run.seed_own_parents(app, world, b))
    routes = [
        r
        for r in route_table(app)
        if r.key == "PUT /api/v1/documents/{document_type}/{document_id}/tags"
    ]
    monkeypatch.setattr(LabelRepository, "_rows", unscoped)
    failures = asyncio.run(run.sweep_nested(app, world, b, routes))
    assert any("[groups]" in f and "A's id answers" in f for f in failures), failures


def test_plant_15_ids_in_dicts_deep_down_and_in_untyped_values_are_found():
    uid = {"type": "string", "format": "uuid"}
    deep: dict[str, Any] = {"type": "object", "properties": {"deep_id": uid}}
    for level in range(9):
        deep = {"type": "object", "properties": {f"l{level}": deep}}
    body = {
        "type": "object",
        "properties": {
            "deep": deep,
            "keyed": {"type": "object", "propertyNames": {"format": "uuid"}},
            "valued": {"type": "object", "additionalProperties": {"type": "array", "items": uid}},
            "free": {"type": "object", "additionalProperties": True},
            "again": {"$ref": "#/Body"},
        },
    }
    operation = {"requestBody": {"content": {"application/json": {"schema": {"$ref": "#/Body"}}}}}
    spec = {"Body": body}
    assert uuid_fields(spec, operation) == [("b", "deep_id"), ("b", "keyed"), ("b", "valued{}")]
    assert untyped_fields(spec, operation) == {"free{}"}


def test_plant_16_an_untyped_field_nobody_described_fails_the_sweep(world, monkeypatch):  # type: ignore[no-untyped-def]
    monkeypatch.delitem(run.UNTYPED, "answers{}")
    _, b = clients(world)
    key = "PUT /api/v1/vendors/{id}/onboarding/answers"
    routes = [r for r in route_table(app) if r.key == key]
    failures = asyncio.run(run.sweep_routes(app, world, b, routes))
    assert any("'answers{}' is untyped" in f for f in failures), failures


def test_plant_4_403_for_a_foreign_id_and_404_for_a_random_one_fails_the_sweep(world):  # type: ignore[no-untyped-def]
    def read(id: str, _user: Member):  # type: ignore[no-untyped-def]
        if unit_by_id(world.conn, id) is not None:
            raise ProblemError(ErrorCode.FORBIDDEN)
        raise ProblemError(ErrorCode.NOT_FOUND)

    with planted({f"{PLANT}/forbidden/{{id}}": read}):
        failures = plant_sweep(world)
    assert any("_plant/forbidden/{id}" in f and "expected 404, got 403" in f for f in failures), (
        failures
    )


def test_an_unmapped_new_route_fails_by_name(world):  # type: ignore[no-untyped-def]
    def read(thing_id: str, _user: Member):  # type: ignore[no-untyped-def]
        return {}

    with planted({f"{PLANT}/unmapped/{{thing_id}}": read}):
        failures = plant_sweep(world)
    assert any("unmapped path parameter 'thing_id'" in f for f in failures), failures


def test_zz_every_swept_write_reaches_its_record_for_a(world):  # type: ignore[no-untyped-def]
    a, _ = clients(world)
    failures = asyncio.run(run.a_writes(app, world, a, route_table(app)))
    assert not failures, "\n".join(failures)
