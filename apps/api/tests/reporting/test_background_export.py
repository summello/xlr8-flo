"""RPT-011, IMP-012, PERF-004, D-60..D-62 (E15-S09): background exports on real Postgres."""

import asyncio
import random
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from uuid import UUID, uuid4

import psycopg
import pytest

from flo.api.authz_factory import production_authorization_resolver
from flo.api.health import app
from flo.api.imports import get_import_storage
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.jobs.runner import JobRunner
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.reporting import background, export, service
from flo.modules.reporting.schemas import KpiScope
from tests.isolation.test_real_sessions import client, headers, login
from tests.notifications.test_deep_links import actor, bu
from tests.org.test_bootstrap import connection_url
from tests.reporting.test_drill import tree as tree
from tests.reporting.test_export import ORG, org_admin, run, too_large
from tests.reporting.test_row_authorization import world as world
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_lifecycle import sql

EXPORTS = "/api/v1/reporting/exports"


class MemoryStorage:
    def __init__(self):
        self.objects = {}
        self.on_put = None
        self.fail_put = self.fail_delete = 0

    def put(self, key, data, *, content_type):
        if self.on_put:
            self.on_put()
        if self.fail_put:
            self.fail_put -= 1
            raise OSError("bucket secret-host.internal refused the write")
        self.objects[key] = data

    def get(self, key):
        return self.objects[key]

    def delete(self, key):
        if self.fail_delete:
            self.fail_delete -= 1
            raise OSError("delete failed")
        self.objects.pop(key, None)

    def usage_bytes(self):
        return sum(len(v) for v in self.objects.values())


@pytest.fixture
def storage(tree):
    held = MemoryStorage()
    app.dependency_overrides[get_import_storage] = lambda: held
    return held


def request(w, target=ORG, fmt="html", user=None):
    return service.request_export(
        w.db[0],
        Scope(w.db[1]),
        user or w.db[3],
        target,
        service.ExportView("month", "fiscal_year", None, None),
        fmt,
        "UTC",
        service.Marks(".", ","),
    )


def tick(w, storage):
    """One runner pass over every due job, as the cron tick does it."""
    url = connection_url(w.db[0])

    def connect():
        return psycopg.connect(url)

    # Its own connection: the race test runs this on a second thread.
    with connect() as conn:
        conn.execute("UPDATE job SET run_after=now() WHERE state='queued'")

    with connect() as conn:
        return JobRunner(
            conn,
            {
                service.EXPORT_JOB_KIND: service.export_job_handler(
                    connect, production_authorization_resolver, lambda: storage
                ),
                service.PURGE_JOB_KIND: service.purge_job_handler(connect, lambda: storage),
            },
            random_fraction=random.random,
        ).run(25.0)


def row(w, export_id, columns="status"):
    [found] = sql(w.db, f"SELECT {columns} FROM report_export WHERE id=%s", (export_id,))
    return found


def count(w, table, where="true", params=()):
    return sql(w.db, f"SELECT count(*) FROM {table} WHERE {where}", params)[0][0]


def audits(w, action):
    return count(w, "audit_log", "action=%s", (action,))


def notices(w, event):
    return sql(w.db, "SELECT recipient_id, link FROM notification WHERE event=%s", (event,))


def read(w, export_id, user=None):
    return service.get_export(w.db[0], Scope(w.db[1]), user or w.db[3], export_id)


def cancel(w, export_id, user=None):
    return service.cancel_export(w.db[0], Scope(w.db[1]), user or w.db[3], export_id)


def grant_admin(w):
    """The requester holds exactly an organization-level administrator grant."""
    sql(w.db, "DELETE FROM user_role WHERE user_id=%s RETURNING user_id", (w.db[3],))
    role, target = org_admin(w)
    w.identity.grant_role(w.db[3], w.roles[role].id, target)


def revoke(w):
    sql(w.db, "DELETE FROM user_role WHERE user_id=%s RETURNING user_id", (w.db[3],))


def problem(call):
    with pytest.raises(ProblemError) as caught:
        call()
    return caught.value


def session(w, scenario):
    async def go():
        async with client(app) as browser:
            await login(browser)
            grant_admin(w)
            return await scenario(browser)

    return asyncio.run(go())


def as_member(email, scenario):
    async def go():
        async with client(app) as browser:
            await login(browser, email=email, enroll=False)
            return await scenario(browser)

    return asyncio.run(go())


# -- request ------------------------------------------------------------------------------


def test_request_is_queued_once_per_idempotency_key(tree):
    w = tree

    async def scenario(browser):
        send = headers(browser, "export-1")
        first = await browser.post(EXPORTS, headers=send, json={"format": "html"})
        replay = await browser.post(EXPORTS, headers=send, json={"format": "html"})
        reused = await browser.post(EXPORTS, headers=send, json={"format": "pdf"})
        return first, replay, reused

    first, replay, reused = session(w, scenario)
    assert first.status_code == 202, first.text
    body = first.json()
    assert body["status"] == "queued" and body["target"] == {"kind": "organization", "id": None}
    assert body["request"] == {"grain": "month", "period": "fiscal_year", "from": None, "to": None}
    assert not {"storage_key", "requester_id", "job_id"} & body.keys()
    assert replay.json() == body
    assert reused.status_code == 422 and "idempotency" in reused.json()["type"], reused.text
    assert count(w, "report_export") == 1
    [(payload, job_id)] = sql(w.db, "SELECT payload, id FROM job WHERE kind='report-export'")
    assert payload == {"export_id": body["id"]}
    assert row(w, body["id"], "job_id")[0] == job_id
    assert audits(w, "report.export.requested") == 1


def test_bad_zone_and_marks_are_refused_as_the_sync_export_refuses_them(tree):
    w = tree

    async def scenario(browser):
        return [
            await browser.post(
                EXPORTS, headers=headers(browser, key), json={"format": "html"} | bad
            )
            for key, bad in (
                ("z", {"time_zone": "Mars/Base"}),
                ("m", {"decimal_mark": ",", "group_mark": ","}),
                ("i", {"period": "range", "from": "2026-05-02", "to": "2026-05-01"}),
                ("o", {"period": "range", "from": "2026-05-02"}),
            )
        ]

    responses = session(w, scenario)
    assert [r.status_code for r in responses] == [422] * 4
    assert [r.json()["errors"][0]["field"] for r in responses[2:]] == ["range", "range"]
    assert count(w, "report_export") == 0


# -- run ----------------------------------------------------------------------------------


def _stable(html: bytes) -> str:
    return re.sub(r"\d{4}-\d\d-\d\d[ T]\d\d:\d\d(:\d\d(\.\d+)?)?", "", html.decode())


def test_a_run_stores_the_sync_render_and_notifies_the_requester(tree, storage, monkeypatch):
    w = tree
    grant_admin(w)
    # The sync ceiling must not reach the background render.
    monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 1)
    queued = request(w)
    assert tick(w, storage).done == 1
    monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 5000)
    done = read(w, queued.id)
    assert done.status == "done", done.error
    assert done.progress and (done.progress.current, done.progress.total) == (3, 3)
    assert done.progress.message == "Ready"
    assert done.expires_at - done.finished_at == timedelta(days=7)
    [stored] = storage.objects.values()
    # Left behind, the daily purge would delete the file of a finished export.
    assert sql(w.db, "SELECT storage_key FROM pending_object") == []
    assert _stable(stored) == _stable(run(w, fmt="html").data)
    assert done.size_bytes == len(stored)
    node = service.organization(w.db[0], Scope(w.db[1]), None, 5000, granted=_grant(w))
    assert done.rows == export.table_row_count(node)
    assert notices(w, "report.export.ready") == [(w.db[3], "/reporting/exports")]


def _grant(w):
    with production_authorization_resolver(Scope(w.db[1])) as resolver:
        return resolver.granted_scopes(w.db[3], "report.view")


def test_the_background_ceiling_fails_the_export_and_stores_nothing(tree, storage, monkeypatch):
    w = tree
    grant_admin(w)
    monkeypatch.setattr(background, "MAX_BACKGROUND_EXPORT_ROWS", 2)
    queued = request(w)
    assert tick(w, storage).done == 1
    failed = read(w, queued.id)
    assert (failed.status, failed.error) == ("failed", background.TOO_LARGE)
    assert storage.objects == {}
    assert notices(w, "report.export.failed") == [(w.db[3], "/reporting/exports")]


def test_the_sync_export_keeps_its_ceiling(tree, monkeypatch):
    monkeypatch.setattr(export, "MAX_EXPORT_ROWS", 2)
    too_large(lambda: run(tree))


def test_a_grant_lost_before_the_run_fails_the_export(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w, KpiScope(kind="unit", id=w.bu_a.id))
    revoke(w)
    assert tick(w, storage).done == 1
    failed = read(w, queued.id)
    assert (failed.status, failed.error) == ("failed", background.NO_ACCESS)
    assert storage.objects == {}


# -- download (D-60) ----------------------------------------------------------------------


def test_only_the_requester_downloads_and_only_while_they_may_view(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w, KpiScope(kind="unit", id=w.bu_a.id))
    tick(w, storage)
    path = f"{EXPORTS}/{queued.id}"
    actor(w.db, "other@example.test", ("report.view",))  # organization-wide viewer

    async def mine(browser):
        allowed = await browser.get(f"{path}/file")
        revoke(w)
        refused = await browser.get(f"{path}/file")
        return allowed, refused

    allowed, refused = session(w, mine)
    assert allowed.status_code == 200, allowed.text
    assert allowed.content == next(iter(storage.objects.values()))
    assert allowed.headers["cache-control"] == "no-store"
    assert allowed.headers["content-disposition"].startswith("attachment; filename=")
    assert refused.status_code == 404
    [(after,)] = sql(w.db, "SELECT after FROM audit_log WHERE action='report.export'")
    assert set(after) == {
        "format",
        "scope",
        "grain",
        "period",
        "from",
        "to",
        "rows",
        "export_id",
    }
    assert after["export_id"] == str(queued.id) and after["from"] and after["to"]

    async def theirs(browser):
        listed = await browser.get(EXPORTS)
        return listed, [
            await browser.get(path),
            await browser.get(f"{path}/file"),
            await browser.post(f"{path}/cancel", headers=headers(browser, "theirs")),
        ]

    listed, hidden = as_member("other@example.test", theirs)
    assert listed.json() == []
    assert [r.status_code for r in hidden] == [404, 404, 404], [r.text for r in hidden]


def test_a_unit_grant_holder_downloads_their_unit_export(tree, storage):
    w = tree
    user = actor(w.db, "unit@example.test", ("report.view",), bu(w.bu_a.id))
    queued = request(w, KpiScope(kind="unit", id=w.bu_a.id), user=user)
    tick(w, storage)

    async def scenario(browser):
        return await browser.get(f"{EXPORTS}/{queued.id}/file")

    assert as_member("unit@example.test", scenario).status_code == 200


# -- tenancy ------------------------------------------------------------------------------


def test_foreign_tenant_cannot_request(tree):
    w = tree

    async def scenario(browser):
        return [
            await browser.post(
                EXPORTS, headers=headers(browser, key), json={"format": "html"} | target
            )
            for key, target in (
                ("p", {"project_id": str(w.PX.id)}),
                ("u", {"unit_id": str(w.PX.bu_id)}),
            )
        ]

    assert [r.status_code for r in session(w, scenario)] == [404, 404]
    assert count(w, "report_export") == 0


def test_foreign_tenant_rows_are_invisible(tree, storage):
    w = tree
    foreign = uuid4()
    with correlation_context("foreign"), tenant_transaction(w.db[0], Scope(w.db[2])):
        w.db[0].execute(
            "INSERT INTO report_export (org_id,id,requester_id,target_kind,format,request) "
            "VALUES (%s,%s,%s,'organization','html','{}')",
            (w.db[2], foreign, w.db[3]),
        )

    async def scenario(browser):
        listed = await browser.get(EXPORTS)
        path = f"{EXPORTS}/{foreign}"
        return listed, [
            await browser.get(path),
            await browser.get(f"{path}/file"),
            await browser.post(f"{path}/cancel", headers=headers(browser, "f")),
        ]

    listed, hidden = session(w, scenario)
    assert listed.status_code == 200 and listed.json() == []
    assert [r.status_code for r in hidden] == [404, 404, 404], [r.text for r in hidden]


# -- cancel (D-62) ------------------------------------------------------------------------


def test_a_queued_export_cancels_at_once_and_the_job_does_nothing(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w)

    async def scenario(browser):
        first = await browser.post(f"{EXPORTS}/{queued.id}/cancel", headers=headers(browser, "c"))
        again = await browser.post(f"{EXPORTS}/{queued.id}/cancel", headers=headers(browser, "d"))
        return first, again

    first, again = session(w, scenario)
    assert (first.status_code, first.json()["status"]) == (202, "cancelled"), first.text
    assert again.status_code == 409
    assert again.json()["checks"] == {"problem": "export_not_cancellable"}
    assert tick(w, storage).done == 1
    assert row(w, queued.id)[0] == "cancelled" and storage.objects == {}
    assert audits(w, "report.export.cancel") == 1


def test_a_running_export_stops_at_the_next_checkpoint(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w)
    sql(w.db, "UPDATE report_export SET status='running' WHERE id=%s RETURNING id", (queued.id,))
    asked = cancel(w, queued.id)
    assert asked.status == "running"
    tick(w, storage)
    assert row(w, queued.id)[0] == "cancelled"
    assert storage.usage_bytes() == 0 and notices(w, "report.export.ready") == []


def test_a_cancel_during_the_render_is_honoured_before_saving(tree, storage, monkeypatch):
    w = tree
    grant_admin(w)
    queued = request(w)
    real = background.build_export

    def build_then_cancel(*args, **kwargs):
        built = real(*args, **kwargs)
        with psycopg.connect(connection_url(w.db[0])) as other, correlation_context("c"):
            service.cancel_export(other, Scope(w.db[1]), w.db[3], queued.id)
        return built

    puts = []
    storage.on_put = lambda: puts.append(1)
    monkeypatch.setattr(background, "build_export", build_then_cancel)
    tick(w, storage)
    assert row(w, queued.id)[0] == "cancelled" and puts == []


def test_a_late_cancel_is_never_lost(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w)
    storage.on_put = lambda: cancel(w, queued.id)
    tick(w, storage)
    assert row(w, queued.id)[0] == "cancelled"
    assert storage.objects == {} and notices(w, "report.export.ready") == []


def test_a_cancelled_upload_that_will_not_delete_keeps_its_pending_key(tree, storage):
    """E30-S13 P1: no row names the file, so the purge must still be able to find it."""
    w = tree
    grant_admin(w)
    queued = request(w)
    storage.on_put = lambda: cancel(w, queued.id)
    storage.fail_delete = 1
    tick(w, storage)
    assert row(w, queued.id, "storage_key")[0] is None
    [(key,)] = sql(w.db, "SELECT storage_key FROM pending_object")
    assert list(storage.objects) == [str(key)]


def test_finished_exports_cannot_be_cancelled(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w)
    tick(w, storage)
    assert problem(lambda: cancel(w, queued.id)).checks == {"problem": "export_not_cancellable"}
    assert problem(lambda: cancel(w, queued.id, user=uuid4())).code == ErrorCode.NOT_FOUND
    assert audits(w, "report.export.cancel") == 0


def test_cancel_racing_start_has_exactly_one_outcome(tree, storage):
    """The job's claim and the cancel meet on the row lock the test holds, then are released."""
    w = tree
    grant_admin(w)
    queued = request(w)
    url = connection_url(w.db[0])

    def cancelling():
        with psycopg.connect(url) as conn, correlation_context("race"):
            return service.cancel_export(conn, Scope(w.db[1]), w.db[3], queued.id)

    # The holder closes before the pool joins, so a failed assertion releases the row lock.
    with ThreadPoolExecutor(2) as pool, psycopg.connect(url) as holder:
        holder.execute("SELECT 1 FROM report_export WHERE id=%s FOR UPDATE", (queued.id,))
        asked = pool.submit(cancelling)
        _wait_for_lock(url, 1)  # the cancel queues first for the row
        job = pool.submit(tick, w, storage)
        _wait_for_lock(url, 2)
        holder.commit()
        assert asked.result(timeout=30).status == "cancelled"
        job.result(timeout=30)
    assert row(w, queued.id)[0] == "cancelled"
    assert storage.objects == {} and notices(w, "report.export.ready") == []


def _wait_for_lock(url, waiting):
    with psycopg.connect(url, autocommit=True) as watch:
        for _ in range(500):
            [held] = watch.execute(
                "SELECT count(*) FROM pg_stat_activity "
                "WHERE datname=current_database() AND wait_event_type='Lock'"
            ).fetchone()
            if held >= waiting:
                return
            watch.execute("SELECT pg_sleep(0.02)")
    raise AssertionError("nothing is waiting for the row")


# -- limit --------------------------------------------------------------------------------


def test_a_fourth_open_export_is_refused_even_when_two_arrive_together(tree):
    w = tree
    url = connection_url(w.db[0])
    for _ in range(2):
        request(w)
    barrier = Barrier(2)

    def one(_):
        with psycopg.connect(url) as conn, correlation_context("limit"):
            barrier.wait()
            # Hold the transaction open so an unserialized rival would not see this insert.
            with tenant_transaction(conn, Scope(w.db[1])):
                try:
                    service.request_export(
                        conn,
                        Scope(w.db[1]),
                        w.db[3],
                        ORG,
                        service.ExportView("month", "fiscal_year", None, None),
                        "html",
                        "UTC",
                        service.Marks(".", ","),
                    )
                except ProblemError as refused:
                    return refused.checks["problem"]
                conn.execute("SELECT pg_sleep(0.5)")
                return "queued"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(one, range(2))) == ["queued", "too_many_exports"]
    assert count(w, "report_export") == 3
    assert problem(lambda: request(w)).code == ErrorCode.CONFLICT


# -- purge (D-61) -------------------------------------------------------------------------


def test_an_expired_file_is_deleted_and_the_export_reads_expired(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w)
    tick(w, storage)
    assert service.enqueue_purge_due(w.db[0]) == 0
    sql(w.db, "UPDATE report_export SET expires_at=now() - interval '1s' RETURNING id")
    assert service.enqueue_purge_due(w.db[0]) == 1
    storage.fail_delete = 1
    assert tick(w, storage).dead == 1
    assert row(w, queued.id)[0] == "done"  # still due, so the next tick finds it again
    assert service.enqueue_purge_due(w.db[0]) == 1
    assert tick(w, storage).done == 1
    assert row(w, queued.id, "status, storage_key") == ("expired", None)
    assert storage.usage_bytes() == 0
    assert service.enqueue_purge_due(w.db[0]) == 0

    async def scenario(browser):
        return await browser.get(f"{EXPORTS}/{queued.id}/file")

    assert session(w, scenario).status_code == 404


# -- retry --------------------------------------------------------------------------------


def test_a_retried_attempt_claims_the_running_row_and_finishes(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w)
    storage.fail_put = 1
    assert tick(w, storage).retried == 1
    assert row(w, queued.id)[0] == "running"
    assert tick(w, storage).done == 1
    assert row(w, queued.id)[0] == "done" and len(storage.objects) == 1


def test_the_last_failed_attempt_says_nothing_internal(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w)
    storage.fail_put = 3
    assert [(tick(w, storage).retried) for _ in range(2)] == [1, 1]
    assert tick(w, storage).dead == 1
    assert row(w, queued.id, "status, error") == ("failed", background.BUILD_FAILED)
    assert storage.objects == {}
    assert sql(w.db, "SELECT state FROM job WHERE kind='report-export'") == [("dead",)]
    assert notices(w, "report.export.failed") == [(w.db[3], "/reporting/exports")]


def test_a_notice_that_never_saves_still_leaves_the_export_failed(
    tree, storage, monkeypatch, caplog
):
    w = tree
    grant_admin(w)

    def refuse(*args, **kwargs):
        raise RuntimeError("notify failed")

    monkeypatch.setattr(background, "notify", refuse)
    broken = request(w)
    storage.fail_put = 3
    assert [tick(w, storage).retried for _ in range(2)] == [1, 1]
    assert tick(w, storage).dead == 1
    assert row(w, broken.id, "status, error") == ("failed", background.BUILD_FAILED)
    [(state, last_error)] = sql(
        w.db, "SELECT state, last_error FROM job WHERE kind='report-export'"
    )
    assert (state, last_error) == ("dead", "OSError")  # the build's failure, not the notice's
    # An expected failure stays an outcome (job done), not an incident.
    lost = request(w)
    revoke(w)
    assert tick(w, storage).done == 1
    assert row(w, lost.id, "status, error") == ("failed", background.NO_ACCESS)
    assert "business_monitor=report_export_notice_failed" in caplog.text


def test_a_stored_file_is_removed_when_the_final_update_fails(tree, storage, monkeypatch):
    w = tree
    grant_admin(w)
    request(w)

    def refuse(*args, **kwargs):
        raise RuntimeError("notify failed")

    monkeypatch.setattr(background, "notify", refuse)
    assert tick(w, storage).retried == 1
    assert storage.objects == {}


def test_the_file_route_target_is_the_projects(tree, storage):
    w = tree
    user = actor(w.db, "project@example.test", ("report.view",), bu(w.bu_a.id))
    queued = request(w, KpiScope(kind="project", id=w.PA.id), user=user)
    tick(w, storage)
    assert row(w, queued.id)[0] == "done"

    async def scenario(browser):
        return await browser.get(f"{EXPORTS}/{queued.id}/file")

    assert as_member("project@example.test", scenario).status_code == 200


def test_export_ids_are_uuids_not_storage_keys(tree, storage):
    w = tree
    grant_admin(w)
    queued = request(w)
    tick(w, storage)
    [key] = storage.objects
    assert str(UUID(key)) == key and key != str(queued.id)
    assert key not in read(w, queued.id).model_dump_json()
