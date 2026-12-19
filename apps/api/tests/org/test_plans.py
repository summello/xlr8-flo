"""Plan limits (E18-S04): TEN-004 refusals, TEN-005 exemptions, and two-writer races."""

import asyncio
import threading
import time
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.errors import ProblemError
from flo.kernel.identity.local import build_local_identity_provider
from flo.kernel.logging import correlation_context
from flo.kernel.migrate import discover_migrations
from flo.kernel.multipart import MultipartUpload
from flo.kernel.outbox.store import UNMETERED_EMAIL_TEMPLATES
from flo.kernel.session.store import RequestDevice
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.collaboration.service import CollaborationService
from flo.modules.identity.invitation import InvitationService
from flo.modules.identity.schemas import InvitationAccept, InvitationCreate
from flo.modules.org import plans
from flo.modules.org.schemas import MasterCreate, OrgUnitCreate
from flo.modules.org.service import OrgService
from flo.modules.projects.schemas import ProjectCreate
from flo.modules.projects.service import ProjectService
from flo.modules.purchasing import transmission
from tests.collaboration.conftest import collaboration_db as collaboration_db  # noqa: F401
from tests.collaboration.test_attachments import document, upload
from tests.imports.test_upload import MemoryStorage
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, connection_url, create, settings
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import project, unit

DEVICE = RequestDevice("203.0.113.0/24", "test")


@pytest.fixture
def tenants(bootstrap_db):
    conn = bootstrap_db
    a = create(conn).org_id
    b = create(conn, "SECOND", "second@example.test").org_id
    return conn, a, b


def rows(conn, query, params=()):
    with conn.transaction():
        return conn.execute(query, params).fetchall()


def one(conn, query, params=()):
    return rows(conn, query, params)[0][0]


def override(conn, limit, maximum, code="FIRST"):
    assert plans.set_limit(conn, code, limit, maximum)


def admin(conn, org):
    return one(
        conn,
        "SELECT identity_id FROM identity_membership WHERE org_id=%s ORDER BY created_at LIMIT 1",
        (org,),
    )


def invitations(conn, clock=None):
    return InvitationService(conn, settings(conn), **({"clock": clock} if clock else {}))


def invite(conn, org, email, clock=None):
    with correlation_context("plan-test"):
        return invitations(conn, clock).issue(
            Scope(org),
            admin(conn, org),
            InvitationCreate(email=email, role_code="executive-viewer", scope_type="org"),
            DEVICE,
        )


def project_setup(conn, org):
    who = admin(conn, org)
    units = OrgService(conn, Scope(org), who)
    with correlation_context("plan-test"):
        unit = units.create_unit(OrgUnitCreate(code="PLAN", name="Plans", kind="bu"))
        for kind, attributes in (
            ("department", {}),
            ("ledger_account", {"account_type": "expense"}),
        ):
            units.create_master(
                kind,
                MasterCreate(
                    code="ZZ",
                    name="ZZ",
                    attributes=attributes,
                    effective_from=datetime(2026, 1, 1, tzinfo=UTC).date(),
                ),
            )
    return unit.id


def new_project(conn, org, unit, name="Project"):
    with correlation_context("plan-test"):
        return ProjectService(conn, Scope(org), admin(conn, org), settings(conn)).create(
            ProjectCreate(
                bu_id=unit,
                name=name,
                department_code="ZZ",
                ledger_account_code="ZZ",
                currency="USD",
            )
        )


def store_file(conn, org, size, storage=None):
    with correlation_context("plan-test"):
        return CollaborationService(
            conn, Scope(org), admin(conn, org), storage or MemoryStorage()
        )._store(
            "requisition",
            uuid4(),
            MultipartUpload(
                "file.pdf", "application/pdf", b"%PDF-" + b"x" * (size - 5), "0" * 64, {}
            ),
        )


def refused(action, limit):
    with pytest.raises(ProblemError) as found:
        action()
    error = found.value
    assert error.checks is not None
    assert (error.checks["problem"], error.checks["limit"]) == ("plan_limit_reached", limit)
    return error


# --- users


def test_users_limit_counts_members_and_pending_invitations(tenants):
    conn, org, _ = tenants
    override(conn, "users", 2)
    first = invite(conn, org, "one@example.test")
    error = refused(lambda: invite(conn, org, "two@example.test"), "users")
    assert error.detail == (
        "Your plan allows 2 users and all are in use. Withdraw an invitation, deactivate a user, "
        "or contact XLR8 FLO support to upgrade your plan."
    )
    assert error.checks == {
        "problem": "plan_limit_reached",
        "limit": "users",
        "used": "2",
        "max": "2",
    }
    assert one(conn, "SELECT count(*) FROM invitation WHERE org_id=%s", (org,)) == 1

    # withdrawing frees the seat
    with correlation_context("plan-test"):
        invitations(conn).withdraw(Scope(org), admin(conn, org), first.id, DEVICE)
    invite(conn, org, "two@example.test")
    # raising the override lifts the refusal
    refused(lambda: invite(conn, org, "three@example.test"), "users")
    override(conn, "users", 3)
    invite(conn, org, "three@example.test")


def test_resend_of_an_expired_invitation_takes_a_seat_again(tenants):
    conn, org, _ = tenants
    past = datetime.now(UTC) - timedelta(days=30)
    old = invite(conn, org, "old@example.test", clock=lambda: past)
    override(conn, "users", 2)
    live = invite(conn, org, "live@example.test")
    actor, scope = admin(conn, org), Scope(org)

    def resend(invitation):
        with correlation_context("plan-test"):
            invitations(conn).resend(scope, actor, invitation, DEVICE)

    refused(lambda: resend(old.id), "users")
    resend(live.id)  # unexpired: already holds its seat


def test_deactivating_a_user_frees_a_seat(tenants):
    conn, org, _ = tenants
    other = admin_id(conn, "second@example.test")
    conn.execute(
        "INSERT INTO identity_membership (identity_id, org_id) VALUES (%s,%s)", (other, org)
    )
    override(conn, "users", 2)
    refused(lambda: invite(conn, org, "next@example.test"), "users")
    conn.execute(
        "UPDATE identity SET status='deactivated', deactivated_at=now() WHERE id=%s", (other,)
    )
    invite(conn, org, "next@example.test")


def test_accept_counts_members_only(tenants):
    conn, org, _ = tenants
    override(conn, "users", 3)
    invite(conn, org, "one@example.test")
    invite(conn, org, "two@example.test")
    override(conn, "users", 2)  # one member, two pending: max - 1 members

    def token(email):
        with tenant_transaction(conn, Scope(org)):
            payload = conn.execute(
                "SELECT payload FROM outbox WHERE payload->>'to' = %s", (email,)
            ).fetchone()[0]
        return payload["context"]["link"].rsplit("/", 1)[1]

    async def accept(email):
        provider = await build_local_identity_provider(conn, settings(conn))
        body = InvitationAccept(
            full_name="Invitee",
            password="disposable invited test passphrase",
            accepted_terms=True,
        )
        with correlation_context("plan-test"):
            await invitations(conn).accept(token(email), body, None, provider, DEVICE)

    asyncio.run(accept("one@example.test"))
    refused(lambda: asyncio.run(accept("two@example.test")), "users")
    assert one(conn, "SELECT count(*) FROM identity WHERE email='two@example.test'") == 0


# --- projects


def test_projects_limit_ignores_deleted_and_generated_and_never_blocks_approval(tenants):
    conn, org, _ = tenants
    unit = project_setup(conn, org)
    override(conn, "projects", 1)
    first = new_project(conn, org, unit)
    error = refused(lambda: new_project(conn, org, unit), "projects")
    assert error.detail == (
        "Your plan allows 1 projects and all are in use. "
        "Contact XLR8 FLO support to upgrade your plan."
    )
    assert one(conn, "SELECT count(*) FROM project WHERE org_id=%s", (org,)) == 1

    # the approval path generates a project even at the limit (TEN-005), and it is not counted
    body = ProjectCreate(
        bu_id=unit,
        name="Generated",
        department_code="ZZ",
        ledger_account_code="ZZ",
        currency="USD",
        owner_id=admin(conn, org),
    )
    with correlation_context("plan-test"):
        ProjectService(conn, Scope(org), admin(conn, org), settings(conn)).create_generated(
            body,
            generated_by_requisition_id=None,
            source_requisition_id=uuid4(),
            reason="approval",
        )
    conn.execute("UPDATE project SET status='deleted' WHERE id=%s", (first.id,))
    new_project(conn, org, unit)


# --- storage


def test_storage_limit_refuses_the_file_that_would_pass_it(tenants):
    conn, org, _ = tenants
    override(conn, "storage", 100)
    storage = MemoryStorage()
    store_file(conn, org, 60, storage)
    error = refused(lambda: store_file(conn, org, 41, storage), "storage")
    assert error.detail == (
        "This file would take your organization over its 100 bytes storage limit. "
        "Contact XLR8 FLO support to upgrade your plan."
    )
    assert len(storage.objects) == 1
    assert one(conn, "SELECT count(*) FROM attachment_version WHERE org_id=%s", (org,)) == 1
    store_file(conn, org, 40, storage)


@pytest.mark.parametrize(
    ("count", "text"),
    [
        (10**9, "1 GB"),
        (2_550_000_000, "2.5 GB"),
        (500_000_000, "500 MB"),
        (999_999, "999999 bytes"),
    ],
)
def test_storage_formatter(count, text):
    assert plans.format_bytes(count) == text


# --- tenancy


def test_one_tenants_usage_never_counts_toward_another(tenants):
    conn, a, b = tenants
    unit_a, unit_b = project_setup(conn, a), project_setup(conn, b)
    for code in ("FIRST", "SECOND"):
        override(conn, "projects", 1, code)
        override(conn, "users", 2, code)
        override(conn, "storage", 100, code)
    new_project(conn, a, unit_a)
    invite(conn, a, "a@example.test")
    store_file(conn, a, 100)
    new_project(conn, b, unit_b)
    invite(conn, b, "b@example.test")
    store_file(conn, b, 100)


# --- two writers


@contextmanager
def writers(conn):
    url = connection_url(conn)
    with (
        psycopg.connect(url, autocommit=True) as first,
        psycopg.connect(url, autocommit=True) as second,
    ):
        yield first, second


def race(conn, org, write):
    """Writer one holds its transaction open until writer two finishes or waits for it."""
    outcome: list[str] = []

    def second_write(connection):
        try:
            write(connection, 2)
            outcome.append("ok")
        except ProblemError as error:
            outcome.append(error.checks["problem"])

    with writers(conn) as (first, second):
        thread = threading.Thread(target=second_write, args=(second,))
        with tenant_transaction(first, Scope(org)):
            write(first, 1)
            thread.start()
            for _ in range(200):
                waiting = one(conn, "SELECT count(*) FROM pg_locks WHERE NOT granted")
                if waiting or not thread.is_alive():
                    break
                time.sleep(0.05)
        thread.join(20)
        assert not thread.is_alive()
    assert outcome == ["plan_limit_reached"]


def test_two_invitations_at_the_last_seat(tenants):
    conn, org, _ = tenants
    override(conn, "users", 2)
    race(conn, org, lambda c, n: invite(c, org, f"race{n}@example.test"))
    assert one(conn, "SELECT count(*) FROM invitation WHERE org_id=%s", (org,)) == 1


def test_two_projects_at_the_last_place(tenants):
    conn, org, _ = tenants
    unit = project_setup(conn, org)
    override(conn, "projects", 1)
    race(conn, org, lambda c, n: new_project(c, org, unit, f"Race {n}"))
    assert one(conn, "SELECT count(*) FROM project WHERE org_id=%s", (org,)) == 1


def test_two_uploads_at_the_last_bytes(tenants):
    conn, org, _ = tenants
    override(conn, "storage", 100)
    race(conn, org, lambda c, n: store_file(c, org, 100))
    assert one(conn, "SELECT count(*) FROM attachment_version WHERE org_id=%s", (org,)) == 1


# --- operator command


def test_set_limit_command_sets_clears_and_audits(tenants, monkeypatch):
    conn, org, _ = tenants
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    audit = (
        "SELECT before, after FROM audit_log WHERE org_id=%s AND action='org.plan_limit_changed' "
        "ORDER BY occurred_at"
    )
    column = "SELECT max_users FROM organization_code WHERE code='FIRST'"
    base = ["set-limit", "--org-code", "first", "--limit", "users", "--max"]
    assert plans.main([*base, "40"]) == 0
    assert one(conn, column) == 40
    assert plans.main([*base, "plan"]) == 0
    assert one(conn, column) is None
    assert rows(conn, audit, (org,)) == [
        ({"limit": "users", "max": 25}, {"limit": "users", "max": 40}),
        ({"limit": "users", "max": 40}, {"limit": "users", "max": 25}),
    ]


@pytest.mark.parametrize(
    ("code", "limit", "maximum"),
    [
        ("NOPE", "users", "5"),
        ("FIRST", "seats", "5"),
        ("FIRST", "users", "0"),
        ("FIRST", "users", "-3"),
        ("FIRST", "users", str(2**31)),
        ("FIRST", "storage", str(2**63)),
    ],
)
def test_set_limit_command_refuses_and_writes_nothing(tenants, monkeypatch, code, limit, maximum):
    conn, _, _ = tenants
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    args = ["set-limit", "--org-code", code, "--limit", limit, "--max", maximum]
    try:
        status = plans.main(args)
    except SystemExit as stopped:
        status = stopped.code
    assert status == 2
    assert one(conn, "SELECT count(*) FROM audit_log WHERE action='org.plan_limit_changed'") == 0
    assert (
        one(conn, "SELECT count(max_users) + count(max_storage_bytes) FROM organization_code") == 0
    )


# --- data and contracts


def test_unmetered_templates_cover_every_purchase_order_template():
    templates = {value for name, value in vars(transmission).items() if name.endswith("TEMPLATE")}
    assert templates and templates <= set(UNMETERED_EMAIL_TEMPLATES)


def test_plan_migration_up_down_up_keeps_organizations(empty_database):
    revisions = discover_migrations(MIGRATIONS)
    plan = next(r for r in revisions if r.path.name.endswith("_plan_limits.py"))
    with psycopg.connect(empty_database, autocommit=True) as conn:
        for revision in revisions:
            if revision is plan:
                break
            revision.upgrade(conn)
        conn.execute("SET session_replication_role = replica")  # a code row needs no parents here
        conn.execute(
            "INSERT INTO organization_code (code, org_id, display_name) "
            "VALUES ('KEEP', %s, 'Kept Co')",
            (uuid4(),),
        )
        kept = "SELECT code, org_id, display_name, is_demo FROM organization_code"
        before = conn.execute(kept).fetchall()
        for _ in range(2):
            plan.upgrade(conn)
            assert conn.execute("SELECT * FROM plan").fetchall() == [
                ("free", 25, 500, 1_000_000_000, 300)
            ]
            conn.execute(
                "INSERT INTO organization_code (code, org_id, display_name) "
                "VALUES ('NEW', %s, 'New Co')",
                (uuid4(),),
            )
            assert conn.execute(
                "SELECT DISTINCT plan_code, max_users, max_projects, max_storage_bytes, "
                "max_monthly_emails FROM organization_code"
            ).fetchall() == [("free", None, None, None, None)]
            assert conn.execute(kept + " WHERE code='KEEP'").fetchall() == before
            conn.execute("DELETE FROM organization_code WHERE code='NEW'")
            plan.downgrade(conn)
            assert conn.execute(kept).fetchall() == before
            with pytest.raises(psycopg.errors.UndefinedTable):
                conn.execute("SELECT * FROM plan")


# --- through the real application


def test_concurrent_uploads_over_http_neither_deadlock_nor_overfill(collaboration_db):
    """The lock lives until the middleware commits on the event loop; a waiter must not block it."""
    db, store, req, _, _ = collaboration_db
    conn = db[0]
    override(conn, "storage", 8)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            url = document(req) + "/attachments"
            return await asyncio.gather(upload(browser, url), upload(browser, url))

    results = asyncio.run(scenario())
    assert sorted(r.status_code for r in results) == [201, 409], [r.text for r in results]
    refusal = next(r for r in results if r.status_code == 409).json()
    assert refusal["checks"]["problem"] == "plan_limit_reached"
    assert refusal["detail"].startswith("This file would take your organization over its 8 bytes")
    assert len(store.objects) == 1


def test_a_tenant_over_every_limit_can_still_sign_in_read_export_and_reset(header_db):
    db = header_db
    conn, org = db[0], db[1]
    bu = unit(db, "OVER")
    project(db, bu=bu)
    project(db, bu=bu)
    for limit in ("users", "projects", "storage", "emails"):
        override(conn, limit, 1)

    async def scenario():
        async with client(app) as browser:
            await login(browser)  # password, then MFA enrolment and confirmation
            listed = await browser.get("/api/v1/projects")
            assert listed.status_code == 200, listed.text
            assert listed.json()["total"] == 2
            exported = await browser.get(
                "/api/v1/reporting/export", params={"format": "xlsx", "grain": "month"}
            )
            assert exported.status_code == 200, exported.text
        async with client(app) as browser:
            await browser.get("/api/v1/auth/csrf")
            reset = await browser.post(
                "/api/v1/auth/reset-request",
                headers=headers(browser, "reset"),
                json={"email": "admin@example.test"},
            )
            assert reset.status_code == 202, reset.text

    asyncio.run(scenario())
    assert one(conn, "SELECT count(*) FROM project WHERE org_id=%s", (org,)) == 2
