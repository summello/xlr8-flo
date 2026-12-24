"""E19-S07: business monitors against real Postgres, read as a role that RLS applies to."""

import asyncio
import json
import logging
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from psycopg import sql

from flo.api.health import app
from flo.api.origin_auth import require_origin_secret
from flo.kernel.jobs.queue import JobQueue
from flo.kernel.jobs.runner import JobRunner, PermanentJobError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.ops import monitors
from flo.modules.org.schemas import MasterCreate
from flo.modules.org.service import OrgService
from tests.isolation.test_real_sessions import client, headers, login
from tests.org.conftest import correlation as correlation
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url, create

NOW = datetime(2026, 12, 13, 6, 30, tzinfo=UTC)
OLD = NOW - timedelta(days=7, minutes=1)
RECENT = NOW - timedelta(days=7) + timedelta(minutes=1)
RUNBOOK = Path(__file__).parents[4] / "docs/ops/business-monitors.md"
KEYS = {"business_monitor", "org_id", "count", "severity", "owner", "runbook"}


@pytest.fixture
def db(bootstrap_db):
    conn = bootstrap_db
    orgs = [create(conn).org_id, create(conn, "SECOND", "second@example.test").org_id]
    # The bootstrap login is a superuser, which RLS never applies to.
    role = sql.Identifier(f"monitor_{uuid4().hex}")
    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(role))
    conn.execute(sql.SQL("GRANT SELECT ON ALL TABLES IN SCHEMA public TO {}").format(role))
    try:
        yield conn, orgs, role
    finally:
        conn.execute("RESET ROLE")
        conn.execute(sql.SQL("DROP OWNED BY {}").format(role))
        conn.execute(sql.SQL("DROP ROLE {}").format(role))


def insert(db, table, **row):
    """Seed one row without building its parents: foreign keys and triggers are off."""
    conn = db[0]
    with conn.transaction():
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                sql.Identifier(table),
                sql.SQL(",").join(map(sql.Identifier, row)),
                sql.SQL(",").join(sql.Placeholder() * len(row)),
            ),
            list(row.values()),
        )


def task(db, org, *, created=OLD, due=None, status="open", instance="running"):
    instance_id = uuid4()
    insert(
        db,
        "approval_instance",
        id=instance_id,
        org_id=org,
        document_type="requisition",
        document_id=uuid4(),
        workflow_version_id=uuid4(),
        document_version=1,
        material_digest="d",
        requester_id=uuid4(),
        status=instance,
        started_at=created,
    )
    insert(
        db,
        "approval_task",
        id=uuid4(),
        org_id=org,
        instance_id=instance_id,
        node_id="n",
        name="Step",
        approver_rule="{}",
        mode="{}",
        allow_repeat=False,
        status=status,
        created_at=created,
        due_at=due,
    )


def reconcile(db, org, status="ok", rows=0, started=NOW - timedelta(hours=4)):
    insert(
        db,
        "reconcile_run",
        id=uuid4(),
        org_id=org,
        started_at=started,
        finished_at=started,
        projects_checked=1,
        drift_rows=rows,
        status=status,
    )


def document(db, org, expiry, required=True):
    code = f"T{uuid4().hex[:8]}"
    insert(
        db,
        "master_record",
        id=uuid4(),
        org_id=org,
        kind="vendor_document_type",
        code=code,
        name=code,
        attributes=json.dumps({"required": required}),
        effective_from="2000-01-01",
    )
    insert(
        db,
        "vendor_document",
        id=uuid4(),
        org_id=org,
        vendor_id=uuid4(),
        type_code=code,
        attachment_id=uuid4(),
        attachment_version_id=uuid4(),
        expiry_date=expiry,
    )


def outbox(db, org, *, state="dead", error="provider refused", created=RECENT):
    outbox_id = uuid4()
    sent = state == "sent"
    insert(
        db,
        "outbox",
        id=outbox_id,
        org_id=org,
        topic="email",
        payload="{}",
        state=state,
        last_error=error,
        idempotency_key=uuid4().hex,
        correlation_id="test",
        created_at=created,
        run_after=created,
        sent_at=created if sent else None,
        provider_message_id="m" if sent else None,
    )
    return outbox_id


def send(db, org, po, *, attempt=1, result=None, outbox_id=None, created=RECENT, result_at=None):
    if outbox_id is None and result != "address_suppressed":
        outbox_id = outbox(db, org, state="sent", error=None)
    insert(
        db,
        "po_transmission",
        org_id=org,
        id=uuid4(),
        po_id=po,
        version=1,
        attempt=attempt,
        recipient_name="Vendor",
        recipient_email="vendor@example.test",
        template_version="po-issued-v1",
        outbox_id=outbox_id,
        result=result,
        result_at=result_at,
        created_by=uuid4(),
        created_at=created,
    )


def run(db, caplog, now=NOW):
    caplog.clear()
    conn = db[0]
    conn.execute(sql.SQL("SET ROLE {}").format(db[2]))
    try:
        with caplog.at_level(logging.INFO):
            report = monitors.run(conn, now=now)
    finally:
        conn.execute("RESET ROLE")
    records = [r for r in caplog.records if getattr(r, "business_monitor", None)]
    return report, {(r.business_monitor, getattr(r, "org_id", None)): r for r in records}


def counts(db, caplog, name):
    records = run(db, caplog)[1]
    assert {key[0] for key in records} <= {name}, records.keys()
    return {org: records[name, org].count for _, org in records}


def test_healthy_data_gives_no_record(db, caplog):
    org = db[1][0]
    task(db, org, created=RECENT, due=NOW + timedelta(minutes=1))
    reconcile(db, org)
    document(db, org, NOW.date())
    document(db, org, NOW.date() - timedelta(days=1), required=False)
    send(db, org, uuid4(), result="delivered")
    outbox(db, org, state="failed")
    report, records = run(db, caplog)
    assert records == {}
    assert (report.organizations, report.alerts, report.failures) == (2, 0, 0)


def test_stuck_approvals_count_open_tasks_past_seven_days_or_due(db, caplog):
    org = db[1][0]
    task(db, org)  # older than 7 days
    task(db, org, created=RECENT, due=NOW - timedelta(minutes=1))  # past due
    task(db, org, created=RECENT, due=NOW + timedelta(minutes=1))
    task(db, org, status="completed")
    task(db, org, status="cancelled")
    task(db, org, instance="withdrawn")
    assert counts(db, caplog, "stuck_approvals") == {str(org): 2}


@pytest.mark.parametrize(
    ("status", "rows", "age", "expected"),
    [
        ("drift", 3, 1, 3),
        ("failed", 0, 1, 1),
        ("ok", 0, 49, 1),
        ("ok", 0, 47, None),
    ],
)
def test_unreconciled_balance_reads_the_latest_run(db, caplog, status, rows, age, expected):
    org = db[1][0]
    reconcile(db, org, "drift", 9, NOW - timedelta(days=30))  # superseded by the later run
    reconcile(db, org, status, rows, NOW - timedelta(hours=age))
    want = {} if expected is None else {str(org): expected}
    assert counts(db, caplog, "unreconciled_balance") == want


def test_expired_vendor_documents_count_required_types_only(db, caplog):
    org = db[1][0]
    document(db, org, NOW.date() - timedelta(days=1))
    document(db, org, NOW.date() - timedelta(days=400))
    document(db, org, NOW.date())
    document(db, org, NOW.date() - timedelta(days=1), required=False)
    assert counts(db, caplog, "expired_vendor_documents") == {str(org): 2}


def test_dead_outbox_rows_count_inside_seven_days_and_demo_is_excluded(db, caplog):
    org = db[1][0]
    outbox(db, org)
    outbox(db, org, error=None)
    outbox(db, org, created=OLD)
    outbox(db, org, error="demo tenant: external delivery suppressed")
    assert counts(db, caplog, "failed_transmissions") == {str(org): 2}


def test_po_sends_that_need_a_person_count_once_each(db, caplog):
    org = db[1][0]
    send(db, org, uuid4(), result="address_suppressed")  # no outbox row, no result_at
    send(db, org, uuid4(), outbox_id=outbox(db, org))  # dead email, result NULL: once
    send(db, org, uuid4(), result="bounced", created=OLD, result_at=RECENT)
    send(db, org, uuid4(), result="complained", result_at=OLD)  # outside the window
    send(db, org, uuid4(), result="address_suppressed", created=OLD)
    resent = uuid4()
    send(db, org, resent, result="address_suppressed")
    send(db, org, resent, attempt=2, result="delivered")  # the later attempt wins
    assert counts(db, caplog, "failed_transmissions") == {str(org): 3}


def test_each_organization_gets_only_its_own_count_and_only_the_alert_keys(db, caplog):
    first, second = db[1]
    task(db, first)
    for _ in range(2):
        task(db, second)
        outbox(db, second)
    report, records = run(db, caplog)
    assert {key: r.count for key, r in records.items()} == {
        ("stuck_approvals", str(first)): 1,
        ("stuck_approvals", str(second)): 2,
        ("failed_transmissions", str(second)): 2,
    }
    assert report.alerts == 3
    standard = vars(logging.makeLogRecord({})) | {"message": None, "asctime": None}
    for (name, org), record in records.items():
        extra = set(vars(record)) - set(standard) - {"correlation_id", "taskName"}
        assert extra == KEYS, extra
        severity = "warning" if name == "stuck_approvals" else "error"
        assert record.levelno == logging.ERROR
        assert record.getMessage() == (
            f"business_monitor={name} org_id={org} count={record.count} severity={severity} "
            f"owner=operator runbook=docs/ops/business-monitors.md#{name}"
        )


def test_a_raising_monitor_does_not_stop_the_others(db, caplog, monkeypatch):
    first, second = db[1]
    task(db, second)
    outbox(db, first)

    def boom(conn, scope, now):
        if scope == Scope(first):
            conn.execute("SELECT 1/0")
        return 0

    patched = (("broken", "error", boom), *monitors.MONITORS)
    monkeypatch.setattr(monitors, "MONITORS", patched)
    report, records = run(db, caplog)
    assert report.failures == 1
    assert records["broken", str(first)].error == "DivisionByZero"
    assert records["failed_transmissions", str(first)].count == 1
    assert records["stuck_approvals", str(second)].count == 1


def test_route_needs_the_origin_secret_reads_only_and_fails_loudly(db, monkeypatch):
    conn = db[0]
    token = "A" * 32
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    monkeypatch.setenv("ORIGIN_SHARED_SECRET", token)
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", "A" * 43)
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_TIME_COST", "1")
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_MEMORY_COST_KIB", "8192")
    app.dependency_overrides.pop(require_origin_secret, None)
    app.middleware_stack = None
    task(db, db[1][0], created=datetime.now(UTC) - timedelta(days=8))
    path = "/internal/jobs/business-monitors"
    assert path not in app.openapi()["paths"]

    async def post(browser, key, secret=token):
        h = headers(browser, key)
        if secret:
            h["X-FLO-Origin-Secret"] = secret
        return await browser.post(path, headers=h)

    async def scenario():
        async with client(app) as browser:
            await browser.get("/api/v1/auth/sessions", headers={"X-FLO-Origin-Secret": token})
            for secret in (None, "incorrect"):
                assert (await post(browser, uuid4().hex, secret)).status_code == 404
            unkeyed = headers(browser) | {"X-FLO-Origin-Secret": token}
            unkeyed.pop("Idempotency-Key")
            assert (await browser.post(path, headers=unkeyed)).status_code == 400
            for key in ("same", "same"):
                response = await post(browser, key)
                assert response.status_code == 200, response.text
                assert response.json() == {"organizations": 2, "alerts": 1}

            # With a tenant session too, a repeated key runs the job again: never replayed.
            browser.headers["X-FLO-Origin-Secret"] = token
            await login(browser)
            real_run, calls = monitors.run, []

            def spy(*args, **kwargs):
                calls.append(1)
                return real_run(*args, **kwargs)

            monkeypatch.setattr(monitors, "run", spy)
            for _ in range(2):
                response = await post(browser, "signed-in")
                assert response.status_code == 200, response.text
            assert len(calls) == 2
            monkeypatch.setattr(monitors, "run", real_run)

            def boom(*_):
                raise RuntimeError("boom")

            monkeypatch.setattr(monitors, "MONITORS", (("broken", "error", boom),))
            assert (await post(browser, "broken")).status_code == 503

    asyncio.run(scenario())


@pytest.mark.parametrize("name", [name for name, _, _ in monitors.MONITORS])
def test_every_alert_has_a_runbook_heading(name):
    assert f"## {name}" in RUNBOOK.read_text().splitlines()


def test_no_other_emitter_of_the_two_moved_alerts():
    source = Path(monitors.__file__).parents[2]
    for path in source.rglob("*.py"):
        if path != Path(monitors.__file__):
            text = path.read_text()
            for name in ("unreconciled_balance", "expired_vendor_documents"):
                assert f"business_monitor={name}" not in text, path
                assert f'"business_monitor": "{name}"' not in text, path


def test_audit_rows_are_written_whatever_the_log_level(db, correlation):
    conn, (org, _), _ = db
    actor = conn.execute(
        "SELECT identity_id FROM identity_membership WHERE org_id = %s", (org,)
    ).fetchone()[0]

    def audited():
        return conn.execute("SELECT count(*) FROM audit_log").fetchone()[0]

    before = audited()
    logging.disable(logging.CRITICAL)
    try:
        OrgService(conn, Scope(org), actor).create_master(
            "department", MasterCreate(code="QUIET", name="Quiet")
        )
    finally:
        logging.disable(logging.NOTSET)
    assert audited() == before + 1


def test_dead_mail_without_an_organization_is_one_record_that_says_so(db, caplog):
    """E18-S13 P8: sign-up and password-reset mail belongs to nobody a loop over tenants sees."""
    for created in (RECENT, OLD):
        insert(
            db,
            "outbox",
            id=uuid4(),
            identity_id=uuid4(),
            topic="email",
            payload='{"to": "person@example.test"}',
            state="dead",
            last_error="provider refused",
            idempotency_key=uuid4().hex,
            correlation_id="c",
            created_at=created,
            run_after=created,
            expires_at=NOW,
        )
    report, _ = run(db, caplog)
    [record] = [r for r in caplog.records if getattr(r, "business_monitor", None)]
    assert record.getMessage() == (
        "business_monitor=failed_transmissions org_id=none count=1 severity=error owner=operator "
        "runbook=docs/ops/business-monitors.md#failed_transmissions"
    )
    assert record.org_id == "none" and report.alerts == 1


def test_a_demo_organization_raises_no_alert(db, caplog):
    demo, real = db[1]
    db[0].execute("UPDATE organization_code SET is_demo = true WHERE org_id = %s", (demo,))
    for org in (demo, real):
        task(db, org)
    assert counts(db, caplog, "stuck_approvals") == {str(real): 1}


def test_a_dead_job_of_a_demo_organization_is_logged_as_a_warning(db, caplog):
    """Operator, 24 Dec 2026: demo use can show a bug that production has too."""
    demo, real = db[1]
    db[0].execute("UPDATE organization_code SET is_demo = true WHERE org_id = %s", (demo,))
    for org in (demo, real):
        with tenant_transaction(db[0], Scope(org)):
            JobQueue(db[0], Scope(org)).enqueue("test.unknown", {})
    with caplog.at_level(logging.INFO):
        assert JobRunner(db[0], {}, random_fraction=lambda: 0.0).run().dead == 2
    dead = [r for r in caplog.records if getattr(r, "business_monitor", "") == "job_dead"]
    assert {r.org_id: (r.severity, r.demo, r.levelno) for r in dead} == {
        str(demo): ("warning", True, logging.ERROR),
        str(real): ("error", False, logging.ERROR),
    }
    assert len(dead) == 2
    assert sum("demo=True severity=warning" in r.getMessage() for r in dead) == 1


def test_a_dead_job_is_logged_once_without_its_payload_or_error(db, caplog):
    org = db[1][0]
    with tenant_transaction(db[0], Scope(org)):
        job = JobQueue(db[0], Scope(org)).enqueue("test.execute", {"note": "SECRET-payload"})

    def refuse(_):
        raise PermanentJobError("SECRET-error")

    with caplog.at_level(logging.INFO):
        runner = JobRunner(db[0], {"test.execute": refuse}, random_fraction=lambda: 0.0)
        assert runner.run().dead == 1
    [record] = [r for r in caplog.records if getattr(r, "business_monitor", None) == "job_dead"]
    assert record.levelno == logging.ERROR
    assert (record.org_id, record.kind) == (str(org), "test.execute")
    assert str(getattr(job, "id", job)) == record.job_id and "SECRET" not in caplog.text
    assert "\n## job_dead\n" in RUNBOOK.read_text()
