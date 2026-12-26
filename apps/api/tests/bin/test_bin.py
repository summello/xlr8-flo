"""E30-S03: the Bin, through production middleware and Postgres."""

import asyncio
import base64
import json
from decimal import Decimal
from uuid import UUID, uuid4

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.errors import ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.approvals.schemas import WorkflowCreate
from flo.modules.approvals.service import WorkflowService
from flo.modules.identity.service import AuthorizationTarget, ScopeType
from flo.modules.org import plans
from flo.modules.projects.service import ProjectService
from flo.modules.requisitions.service import RequisitionService
from tests.approvals.test_workflow_definitions import GRAPH, definition
from tests.approvals.test_workflow_definitions import draft as workflow_draft
from tests.approvals.test_workflow_definitions import svc as workflow_svc
from tests.authz.conftest import ROOT, load_migration
from tests.isolation.test_real_sessions import client, headers, login
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import draft, project, svc, unit
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_lifecycle import command, edit_justification, sql
from tests.requisitions.test_lines import lines_db as lines_db
from tests.requisitions.test_resubmit import (
    detail,
    releases,
    returned_at_step_two,
)
from tests.requisitions.test_resubmit import two_step_db as two_step_db
from tests.vendors.test_vendors import regrant


def projects(db, org=None):
    return ProjectService(db[0], Scope(org or db[1]), db[3])


def row_of(db, table, id):
    return (
        db[0]
        .execute(f"SELECT status,deleted_at,deleted_by FROM {table} WHERE id=%s", (id,))
        .fetchone()
    )


def version_of(db, definition_id, version=1):
    return (
        db[0]
        .execute(
            "SELECT status,row_version FROM workflow_version WHERE definition_id=%s AND version=%s",
            (definition_id, version),
        )
        .fetchone()
    )


def retired_at(db, definition_id):
    return (
        db[0]
        .execute("SELECT retired_at FROM workflow_definition WHERE id=%s", (definition_id,))
        .fetchone()[0]
    )


async def listing(browser, **params):
    response = await browser.get("/api/v1/bin", params=params)
    assert response.status_code == 200, response.text
    return response.json()


async def restore(browser, kind, id, lock, version=None, key=None):
    return await browser.post(
        f"/api/v1/bin/{kind}/{id}/restore",
        json={"workflow_version": version},
        headers=headers(browser, key or uuid4().hex) | {"If-Match": str(lock)},
    )


def run(scenario):
    async def main():
        async with client(app) as browser:
            await login(browser)
            return await scenario(browser)

    return asyncio.run(main())


def problem(response):
    assert response.status_code == 409, response.text
    return response.json()["checks"]["problem"]


def deleted_one_of_each(db):
    bu = unit(db)
    requisition = draft(db, p=project(db, bu))
    request = draft(db, bu)
    plain = project(db, bu)
    workflow = definition(db)
    workflow_draft(db, workflow)
    svc(db).delete(requisition.id)
    svc(db).delete(request.id)
    projects(db).delete(plain.id)
    workflow_svc(db).delete_version(workflow.id, 1)
    return requisition, request, plain, workflow


def test_list_then_restore_each_type_keeps_numbers(header_db):
    db = header_db
    requisition, request, plain, workflow = deleted_one_of_each(db)

    async def scenario(browser):
        rows = (await listing(browser))["rows"]
        assert [r["id"] for r in rows] == [
            str(x.id) for x in (workflow, plain, request, requisition)
        ]
        assert all(r["deleted_at"] and r["deleted_by"] == str(db[3]) for r in rows)
        assert rows[0]["workflow_version"] == 1 and rows[0]["lock_version"] == 2
        assert rows[3]["number"] == requisition.number
        only = await listing(browser, type="project")
        assert [r["id"] for r in only["rows"]] == [str(plain.id)]
        for row in rows:
            args = (row["type"], row["id"], row["lock_version"], row["workflow_version"])
            done = await restore(browser, *args, key="k-" + row["id"])
            assert done.status_code == 200, done.text
            # The lost-response retry replays.
            assert (await restore(browser, *args, key="k-" + row["id"])).json() == done.json()
        assert (await listing(browser))["rows"] == []
        edited = await browser.patch(
            f"/api/v1/requisitions/{requisition.id}",
            json={"title": "Edited"},
            headers=headers(browser, uuid4().hex) | {"If-Match": str(requisition.version + 2)},
        )
        assert edited.status_code == 200, edited.text
        assert edited.json()["number"] == requisition.number

    run(scenario)
    for table, row in (("requisition", requisition), ("requisition", request), ("project", plain)):
        assert row_of(db, table, row.id) == ("draft", None, None)
    assert version_of(db, workflow.id) == ("draft", 3)
    assert retired_at(db, workflow.id) is None
    actions = {
        r[0]
        for r in db[0]
        .execute("SELECT action FROM audit_log WHERE action LIKE '%%.restore'")
        .fetchall()
    }
    assert actions == {
        "requisition.restore",
        "project_request.restore",
        "project.restore",
        "workflow.version.restore",
    }
    workflow_svc(db).publish(workflow.id, 1, True)


def test_the_deleter_is_named_or_else_shown_by_email(header_db):
    db = header_db
    deleted_one_of_each(db)

    async def scenario(browser):
        for name in ("Dana Reyes", None):
            db[0].execute("UPDATE identity SET display_name=%s WHERE id=%s", (name, db[3]))
            email = db[0].execute("SELECT email FROM identity WHERE id=%s", (db[3],)).fetchone()[0]
            db[0].commit()
            rows = (await listing(browser))["rows"]
            assert {r["deleted_by_name"] for r in rows} == {name or email}

    run(scenario)


def test_paging_returns_every_row_once_including_unrecorded_times(header_db):
    db = header_db
    deleted_one_of_each(db)
    bu = unit(db, "BU2")
    old = [draft(db, bu) for _ in range(2)]
    old_project = project(db, bu)
    for row in old:
        svc(db).delete(row.id)
    projects(db).delete(old_project.id)
    with tenant_transaction(db[0], Scope(db[1])):
        ids = [r.id for r in old]
        db[0].execute(
            "UPDATE requisition SET deleted_at=NULL,deleted_by=NULL WHERE id=ANY(%s)", (ids,)
        )
        db[0].execute(
            "UPDATE project SET deleted_at=NULL,deleted_by=NULL WHERE id=%s", (old_project.id,)
        )
    from flo.modules.bin.service import BinService
    from flo.modules.identity.service import AuthorizationResolver

    with tenant_transaction(db[0], Scope(db[1])):
        resolver = AuthorizationResolver(db[0], Scope(db[1]))
        granted = {
            "requisition": resolver.granted_scopes(db[3], "requisition.edit"),
            "project": resolver.granted_scopes(db[3], "project.update"),
            "workflow_version": resolver.granted_scopes(db[3], "workflow.manage"),
        }
    service = BinService(db[0], Scope(db[1]), db[3])
    everything = service.list(granted, None).rows
    assert len(everything) == 7 and [r.deleted_at for r in everything[-3:]] == [None] * 3
    paged, cursor = [], None
    for _ in range(10):
        page = service.list(granted, cursor, page_size=1)
        paged += page.rows
        cursor = page.next_cursor
        if cursor is None:
            break
    assert [r.id for r in paged] == [r.id for r in everything]
    with pytest.raises(ProblemError):
        service.list(granted, "nonsense")


def test_returned_draft_restored_reserves_exactly_once(two_step_db):
    db = two_step_db
    p, row = returned_at_step_two(db)
    svc(db).delete(row.id)

    def reserved():
        return sql(db, "SELECT reserved FROM project_balance WHERE project_id=%s", (p.id,))[0][0]

    assert reserved() == 0
    locked = sql(db, "SELECT version FROM requisition WHERE id=%s", (row.id,))[0][0]
    RequisitionService(db[0], Scope(db[1]), db[3]).restore(row.id, locked)
    # Restoring never moves money.
    assert reserved() == 0 and len(releases(db, row.id)) == 1
    current = detail(db, row.id)
    edit_justification(db, current, "Restored from the Bin")
    command(db, current, note="Back again")
    assert reserved() == Decimal("60.0000")
    held = sql(
        db,
        "SELECT count(*) FROM ledger_entry WHERE source_id=%s AND entry_type='reservation'",
        (row.id,),
    )
    assert held == [(2,)] and len(releases(db, row.id)) == 1


def test_project_refusals_leave_it_deleted(header_db):
    db = header_db
    bu = unit(db)
    parent = project(db, bu)
    child_requisition = draft(db, p=parent)
    plain = project(db, bu)
    svc(db).delete(child_requisition.id)
    projects(db).delete(plain.id)
    projects(db).delete(parent.id)
    # Re-parenting is refused by the hierarchy trigger; only this arrangement needs it.
    db[0].execute("ALTER TABLE project DISABLE TRIGGER USER")
    db[0].execute(
        "UPDATE project SET parent_id=%s,root_id=%s,depth=2 WHERE id=%s",
        (parent.id, parent.id, plain.id),
    )
    db[0].execute("ALTER TABLE project ENABLE TRIGGER USER")

    async def refused_parent(browser):
        rows = {r["id"]: r["lock_version"] for r in (await listing(browser))["rows"]}
        for kind, row in (("requisition", child_requisition), ("project", plain)):
            answer = await restore(browser, kind, row.id, rows[str(row.id)])
            assert problem(answer) == "parent_unavailable"

    run(refused_parent)
    assert row_of(db, "requisition", child_requisition.id)[0] == "deleted"
    assert row_of(db, "project", plain.id)[0] == "deleted"

    used = (
        db[0]
        .execute("SELECT count(*) FROM project WHERE org_id=%s AND status<>'deleted'", (db[1],))
        .fetchone()[0]
    )
    assert plans.set_limit(db[0], "FIRST", "projects", max(used, 1))
    if used == 0:
        project(db, bu)
    version = db[0].execute("SELECT version FROM project WHERE id=%s", (parent.id,)).fetchone()[0]
    with pytest.raises(ProblemError) as refused:
        projects(db).restore(parent.id, version)
    assert refused.value.checks["problem"] == "plan_limit_reached"
    assert row_of(db, "project", parent.id)[0] == "deleted"


def test_a_stale_version_is_refused_and_restores_nothing(header_db):
    db = header_db
    requisition, _, plain, workflow = deleted_one_of_each(db)

    async def scenario(browser):
        for row in (await listing(browser))["rows"]:
            answer = await restore(
                browser, row["type"], row["id"], row["lock_version"] - 1, row["workflow_version"]
            )
            assert problem(answer) == "stale_version", row["type"]

    run(scenario)
    assert row_of(db, "requisition", requisition.id)[0] == "deleted"
    assert row_of(db, "project", plain.id)[0] == "deleted"
    assert version_of(db, workflow.id) == ("deleted", 2)


@pytest.mark.parametrize(
    "parts",
    [
        ["2026-12-20T10:00:00+00:00", "vendor", str(uuid4()), 0],
        ["2026-12-20T10:00:00+00:00", "project", str(uuid4()), 2**31],
        ["2026-12-20T10:00:00+00:00", "project", str(uuid4()), -1],
        ["2026-12-20T10:00:00+00:00", "project", str(uuid4()), float("inf")],
        ["tomorrow", "project", str(uuid4()), 0],
        ["2026-12-20T10:00:00+00:00", "project", "x", 0],
        ["2026-12-20T10:00:00+00:00", "project"],
        7,
    ],
)
def test_a_made_up_cursor_is_422(header_db, parts):
    cursor = base64.urlsafe_b64encode(json.dumps(parts).encode()).decode()

    async def scenario(browser):
        answer = await browser.get("/api/v1/bin", params={"cursor": cursor})
        assert answer.status_code == 422, answer.text

    run(scenario)


def test_workflow_refusals_and_retirement(header_db):
    db = header_db
    first = definition(db)
    workflow_draft(db, first)
    workflow_svc(db).delete_version(first.id, 1)
    assert retired_at(db, first.id) is not None

    # The scope now belongs to another live workflow.
    second = definition(db)
    with pytest.raises(ProblemError) as taken:
        workflow_svc(db).restore(first.id, 1, 2)
    assert taken.value.checks["problem"] == "scope_in_use"
    assert "Another active workflow" in (taken.value.detail or "")
    assert version_of(db, first.id) == ("deleted", 2) and retired_at(db, first.id) is not None

    # Another draft of the same definition.
    workflow_draft(db, second)
    workflow_svc(db).delete_version(second.id, 1)
    workflow_draft(db, second)
    with pytest.raises(ProblemError) as two:
        workflow_svc(db).restore(second.id, 1, 2)
    assert two.value.checks["problem"] == "scope_in_use"
    assert "already has a draft" in (two.value.detail or "")
    assert version_of(db, second.id) == ("deleted", 2)

    # Retired by hand: the draft comes back, the workflow stays retired.
    third = definition(db, document_type="project")
    workflow_draft(db, third)
    db[0].execute(
        "UPDATE workflow_definition SET retired_at=now()-interval '1 day' WHERE id=%s", (third.id,)
    )
    workflow_svc(db).delete_version(third.id, 1)
    assert workflow_svc(db).restore(third.id, 1, 2) is True
    assert version_of(db, third.id) == ("draft", 3) and retired_at(db, third.id) is not None

    # Deleted before the migration: nobody recorded when, so it stays retired.
    fourth = definition(db, document_type="budget_change")
    workflow_draft(db, fourth)
    workflow_svc(db).delete_version(fourth.id, 1)
    db[0].execute("ALTER TABLE workflow_version DISABLE TRIGGER workflow_version_immutable")
    db[0].execute(
        "UPDATE workflow_version SET deleted_at=NULL,deleted_by=NULL WHERE definition_id=%s",
        (fourth.id,),
    )
    db[0].execute("ALTER TABLE workflow_version ENABLE TRIGGER workflow_version_immutable")
    assert workflow_svc(db).restore(fourth.id, 1, 2) is True
    assert version_of(db, fourth.id) == ("draft", 3)


def test_one_key_for_a_second_version_is_refused(header_db):
    db = header_db
    workflow = definition(db)
    workflow_draft(db, workflow)
    workflow_svc(db).delete_version(workflow.id, 1)
    workflow_draft(db, workflow)
    workflow_svc(db).delete_version(workflow.id, 2)

    async def scenario(browser):
        args = ("workflow_version", workflow.id, 2)
        assert (await restore(browser, *args, version=1, key="k-v")).status_code == 200
        second = await restore(browser, *args, version=2, key="k-v")
        assert second.status_code == 422 and "IDEMPOTENCY" in second.text.upper()
        for kind, version in (("workflow_version", None), ("project", 1)):
            bad = await restore(browser, kind, workflow.id, 2, version=version)
            assert bad.status_code in (404, 422), bad.text
        assert (await restore(browser, "workflow_version", workflow.id, 2)).status_code == 422
        unmatched = await browser.post(
            f"/api/v1/bin/workflow_version/{workflow.id}/restore",
            json={"workflow_version": 2},
            headers=headers(browser, uuid4().hex),
        )
        assert unmatched.status_code == 400

    run(scenario)
    assert version_of(db, workflow.id, 2) == ("deleted", 2)


def test_two_concurrent_restores(header_db):
    db = header_db
    row = draft(db, p=project(db, unit(db)))
    svc(db).delete(row.id)
    from tests.org.test_bootstrap import connection_url

    async def scenario():
        def attempt():
            with psycopg.connect(connection_url(db[0]), autocommit=True) as conn:
                try:
                    RequisitionService(conn, Scope(db[1]), db[3]).restore(row.id, 2)
                except ProblemError as error:
                    return error.checks["problem"]
                return "restored"

        return await asyncio.gather(asyncio.to_thread(attempt), asyncio.to_thread(attempt))

    from flo.kernel.logging import correlation_context

    with correlation_context("bin-race"):
        assert sorted(asyncio.run(scenario())) == ["restored", "stale_version"]


@pytest.mark.parametrize(
    ("held", "seen"),
    [
        (["requisition.view", "project.read", "workflow.read"], set()),
        (["requisition.view", "requisition.edit"], {"requisition"}),
        (["project.read", "project.update"], {"project"}),
        (["workflow.read", "workflow.manage"], {"workflow_version"}),
    ],
)
def test_only_whoever_could_delete_sees_and_restores(header_db, held, seen):
    db = header_db
    requisition, _, plain, workflow = deleted_one_of_each(db)
    regrant(db, held)
    targets = [
        ("requisition", requisition.id, requisition.version + 1, None),
        ("project", plain.id, 2, None),
        ("workflow_version", workflow.id, 2, 1),
    ]

    async def scenario(browser):
        assert {r["type"] for r in (await listing(browser))["rows"]} == seen
        for kind, id, lock, version in targets:
            if kind not in seen:
                answer = await restore(browser, kind, id, lock, version)
                assert answer.status_code in (403, 404), (kind, answer.text)

    run(scenario)
    states = {
        "requisition": row_of(db, "requisition", requisition.id)[0],
        "project": row_of(db, "project", plain.id)[0],
        "workflow_version": version_of(db, workflow.id)[0],
    }
    assert set(states.values()) == {"deleted"}


def test_foreign_tenant_bin_is_empty_and_restore_404(header_db):
    db = header_db
    bu = unit(db, org=db[2])
    requisition = draft(db, bu, org=db[2])
    plain = project(db, bu, org=db[2])
    workflow = definition(db, db[2])
    owner = db[0].execute("SELECT id FROM identity WHERE email='second@example.test'").fetchone()[0]
    other = WorkflowService(db[0], Scope(db[2]), owner)
    from flo.modules.approvals.schemas import WorkflowVersionWrite

    other.create_version(workflow.id, WorkflowVersionWrite(graph=GRAPH))
    RequisitionService(db[0], Scope(db[2]), owner).delete(requisition.id)
    ProjectService(db[0], Scope(db[2]), owner).delete(plain.id)
    other.delete_version(workflow.id, 1)

    async def scenario(browser):
        assert (await listing(browser))["rows"] == []
        for kind, id, version in (
            ("requisition", requisition.id, None),
            ("project", plain.id, None),
            ("workflow_version", workflow.id, 1),
            ("requisition", UUID(int=1), None),
        ):
            assert (await restore(browser, kind, id, 2, version)).status_code == 404, kind

    run(scenario)
    assert row_of(db, "requisition", requisition.id)[0] == "deleted"
    assert row_of(db, "project", plain.id)[0] == "deleted"


def test_deleted_version_still_refuses_a_graph_change(header_db):
    db = header_db
    workflow = definition(db)
    workflow_draft(db, workflow)
    workflow_svc(db).delete_version(workflow.id, 1)
    for change in (
        "graph='{}'::jsonb,status='draft',row_version=row_version+1,deleted_at=NULL,deleted_by=NULL",
        "graph='{}'::jsonb",
        "status='published',row_version=row_version+1",
        "status='draft',row_version=row_version+1",  # deletion stamps not cleared
    ):
        with (
            pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
            tenant_transaction(db[0], Scope(db[1])),
        ):
            db[0].execute(f"UPDATE workflow_version SET {change} WHERE status='deleted'")


def test_bin_migration_down_and_up_keeps_rows(header_db):
    db = header_db
    requisition, _, plain, workflow = deleted_one_of_each(db)
    migration = load_migration(ROOT / "migrations" / "20261226_0158_bin.py", "bin_migration")
    migration.downgrade(db[0])
    assert version_of(db, workflow.id) == ("deleted", 2)
    with (
        pytest.raises(psycopg.errors.ObjectNotInPrerequisiteState),
        tenant_transaction(db[0], Scope(db[1])),
    ):
        db[0].execute(
            "UPDATE workflow_version SET status='draft',row_version=row_version+1 "
            "WHERE status='deleted'"
        )
    migration.upgrade(db[0])
    for table, row in (("requisition", requisition), ("project", plain)):
        assert row_of(db, table, row.id) == ("deleted", None, None)
    assert workflow_svc(db).restore(workflow.id, 1, 2) is True


def test_a_scoped_grant_lists_and_restores_only_inside_its_unit(header_db):
    db = header_db
    mine, theirs = unit(db, "MINE"), unit(db, "THEIRS")
    seen, hidden = [], []
    for bu, ids in ((mine, seen), (theirs, hidden)):
        rows = [draft(db, p=project(db, bu)), draft(db, bu)]
        plain = project(db, bu)
        workflow = workflow_svc(db).create(
            WorkflowCreate(
                document_type="requisition", name="Unit", scope_type="bu", scope_id=bu.id
            )
        )
        workflow_draft(db, workflow)
        for row in rows:
            svc(db).delete(row.id)
        projects(db).delete(plain.id)
        workflow_svc(db).delete_version(workflow.id, 1)
        ids.extend(str(x.id) for x in (*rows, plain, workflow))
    regrant(
        db,
        [
            "requisition.view",
            "requisition.edit",
            "project.read",
            "project.update",
            "workflow.read",
            "workflow.manage",
        ],
        AuthorizationTarget(ScopeType.BU, mine.id),
    )

    async def scenario(browser):
        assert sorted(r["id"] for r in (await listing(browser))["rows"]) == sorted(seen)
        for kind, id, version in zip(
            ("requisition", "requisition", "project", "workflow_version"),
            hidden,
            (None, None, None, 1),
            strict=True,
        ):
            answer = await restore(browser, kind, id, 2, version)
            assert answer.status_code == 404, (kind, answer.text)

    run(scenario)
