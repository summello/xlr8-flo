"""E18-S01: seeding, withdrawal (TEN-001, TEN-002) and the post-withdrawal session gate."""

from __future__ import annotations

import asyncio
import subprocess
import sys
import threading
import time
from datetime import UTC, date, datetime, timedelta
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.types.json import Jsonb

from flo.kernel.errors import ProblemError
from flo.kernel.identity.local import build_local_identity_provider
from flo.kernel.logging import correlation_context
from flo.kernel.migrate import discover_migrations
from flo.kernel.session.store import RequestDevice, SessionStore
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.identity.invitation import InvitationService
from flo.modules.identity.schemas import InvitationAccept, InvitationCreate
from flo.modules.identity.service import (
    AuthorizationTarget,
    IdentityAuthorizationService,
    add_identity_membership,
)
from flo.modules.org import deletion
from flo.modules.org.bootstrap import BootstrapConflict
from flo.modules.org.master_kinds import validate_attributes
from flo.modules.org.provisioning import (
    TenantNotFound,
    WithdrawBusy,
    WithdrawHeld,
    WithdrawRefused,
    withdraw,
)
from flo.modules.org.provisioning import main as withdraw_main
from flo.modules.org.service import seed_master_data
from tests.identity.test_invitations import BODY, queued_token
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import ROOT, admin_id, connection_url, create, settings
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db

DEVICE = RequestDevice("203.0.113.0/24", "test")


def store(conn):
    return SessionStore(conn, idle_timeout=timedelta(hours=1), absolute_timeout=timedelta(hours=8))


def audit_actions(conn, org):
    with tenant_transaction(conn, Scope(org)):
        return [
            r[0]
            for r in conn.execute(
                "SELECT action FROM audit_log WHERE org_id = %s ORDER BY id", (org,)
            )
        ]


def one(conn, query, *params):
    return conn.execute(query, params).fetchone()[0]


def scoped_one(conn, org, query, *params):
    # The test role bypasses RLS, so every query names its org explicitly as well.
    with tenant_transaction(conn, Scope(org)):
        return one(conn, query, *params)


# Values for NOT NULL columns whose CHECK constraints reject the generic filler.
OVERRIDES = {
    "requisition": {"standalone": True},
    "ledger_entry": {"amount": 1, "source_type": "system"},
    "vendor": {"availability": "global"},
    "stock_movement": {"kind": "adjustment", "quantity": 1, "source_type": "manual"},
    "stock_count": {"status": "pending", "delta": -1},
    "budget_change_request": {"kind": "adjustment", "status": "pending"},
    "approval_instance": {"status": "running"},
}


def insert_business_row(conn, org, table):
    """One minimal row for `table`; FKs are bypassed (replica role), NOT NULLs are filled."""
    cols = conn.execute(
        """SELECT c.column_name, c.data_type, c.udt_name FROM information_schema.columns c
        WHERE c.table_name = %s AND c.table_schema = 'public' AND c.is_nullable = 'NO'
        AND c.column_default IS NULL AND c.is_generated = 'NEVER'""",
        (table,),
    ).fetchall()
    values = {}
    for name, kind, udt in cols:
        if name == "org_id":
            values[name] = org
        elif kind == "uuid":
            values[name] = uuid4()
        elif kind in ("integer", "bigint", "numeric", "smallint"):
            values[name] = 0
        elif kind == "boolean":
            values[name] = False
        elif kind == "date":
            values[name] = date.today()
        elif kind.startswith("timestamp"):
            values[name] = datetime.now(UTC)
        elif kind == "jsonb":
            values[name] = Jsonb({})
        elif kind == "ARRAY":
            values[name] = []
        elif kind == "USER-DEFINED":
            values[name] = conn.execute(
                "SELECT enumlabel FROM pg_enum e JOIN pg_type t ON t.oid = e.enumtypid "
                "WHERE t.typname = %s ORDER BY enumsortorder LIMIT 1",
                (udt,),
            ).fetchone()[0]
        else:
            values[name] = "X"
    values |= {k: v for k, v in OVERRIDES.get(table, {}).items() if k in values}
    with tenant_transaction(conn, Scope(org)):
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            sql.SQL("INSERT INTO {} ({}) VALUES ({})").format(
                sql.Identifier(table),
                sql.SQL(", ").join(map(sql.Identifier, values)),
                sql.SQL(", ").join(sql.Placeholder() * len(values)),
            ),
            list(values.values()),
        )


def snapshot(conn, org):
    return (
        one(conn, "SELECT count(*) FROM organization_code WHERE org_id = %s", org),
        one(conn, "SELECT count(*) FROM identity_membership WHERE org_id = %s", org),
        one(
            conn,
            "SELECT count(*) FROM auth_session WHERE org_id = %s AND revoked_at IS NULL",
            org,
        ),
        scoped_one(
            conn,
            org,
            "SELECT count(*) FROM organization WHERE withdrawn_at IS NULL AND id = %s",
            org,
        ),
    )


# ---- seeding -------------------------------------------------------------------------------


def test_seed_is_exact_validated_and_idempotent(bootstrap_db):
    conn = bootstrap_db
    org = create(conn).org_id
    with tenant_transaction(conn, Scope(org)):
        rows = conn.execute(
            "SELECT kind, code, attributes FROM master_record WHERE org_id = %s", (org,)
        ).fetchall()
        kinds = sorted(r[0] for r in rows)
        assert kinds.count("uom") == 8 and kinds.count("payment_term") == 4 and len(rows) == 12
        for kind, _, attributes in rows:
            validate_attributes(kind, attributes)  # a typo in the seed fails here
        assert one(conn, "SELECT count(*) FROM workflow_definition WHERE org_id = %s", org) == 0
        assert one(conn, "SELECT count(*) FROM workflow_version WHERE org_id = %s", org) == 0
        seed = conn.execute(
            "SELECT after FROM audit_log WHERE action = 'master_record.seed' AND org_id = %s",
            (org,),
        ).fetchall()
        assert len(seed) == 1 and seed[0][0] == {"inserted": 12}
    assert not create(conn).created
    assert seed_master_data(conn, Scope(org)) == 0
    assert scoped_one(conn, org, "SELECT count(*) FROM master_record WHERE org_id = %s", org) == 12
    assert (
        scoped_one(
            conn,
            org,
            "SELECT count(*) FROM audit_log WHERE action='master_record.seed' AND org_id = %s",
            org,
        )
        == 1
    )


def test_seed_audit_failure_rolls_back_the_seeded_rows_too(bootstrap_db, monkeypatch):
    """The seed audit fails after all 12 inserts; nothing of the tenant may survive."""
    import flo.modules.org.service as org_service

    real = org_service.audit_event
    inserted_before_failure = []

    def fail_seed_audit(conn, scope, **kwargs):
        if kwargs["action"] == "master_record.seed":
            inserted_before_failure.append(
                one(conn, "SELECT count(*) FROM master_record WHERE org_id = %s", scope.org_id)
            )
            raise RuntimeError("planted seed audit failure")
        return real(conn, scope, **kwargs)

    monkeypatch.setattr(org_service, "audit_event", fail_seed_audit)
    with pytest.raises(RuntimeError, match="planted seed audit failure"):
        create(bootstrap_db)
    assert inserted_before_failure == [12]  # the rows existed when the audit failed
    for table in (
        "organization",
        "organization_code",
        "identity",
        "identity_membership",
        "master_record",
        "audit_log",
    ):
        assert one(bootstrap_db, f"SELECT count(*) FROM {table}") == 0


# ---- withdrawal ------------------------------------------------------------------------------


def test_withdraw_fresh_tenant_and_session_gate(bootstrap_db):
    conn = bootstrap_db
    org = create(conn).org_id
    other = create(conn, code="OTHER", email="other@example.test").org_id
    identity = admin_id(conn)
    sessions = store(conn)
    mine = sessions.issue(identity, DEVICE)
    theirs = sessions.issue(admin_id(conn, "other@example.test"), DEVICE)
    assert mine.session.org_id == org
    assert withdraw(conn, org_code="first") == org
    assert snapshot(conn, org)[:3] == (0, 0, 0)
    assert scoped_one(
        conn, org, "SELECT withdrawn_at IS NOT NULL FROM organization WHERE id = %s", org
    )
    actions = audit_actions(conn, org)
    assert actions.count("org.withdraw") == 1 and "org.bootstrap" in actions
    assert "org.withdraw" not in audit_actions(conn, other)
    # P5: a session that slipped in after the cleanup (simulated by un-revoking) is inert.
    conn.execute("UPDATE auth_session SET revoked_at = NULL WHERE id = %s", (mine.session.id,))
    assert sessions.authenticate(mine.cookie_value(), DEVICE) is None
    assert sessions.authenticate(theirs.cookie_value(), DEVICE) is not None
    # a session with org_id IS NULL still authenticates
    conn.execute("UPDATE auth_session SET org_id = NULL WHERE id = %s", (theirs.session.id,))
    assert sessions.authenticate(theirs.cookie_value(), DEVICE) is not None


def test_withdraw_blocks_invitation_accept(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    org = create(conn).org_id
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", "A" * 43)
    service = InvitationService(conn, settings(conn))
    actor = admin_id(conn)
    with correlation_context("provisioning-test"):
        row = service.issue(
            Scope(org),
            actor,
            InvitationCreate(
                email="invitee@example.test", role_code="executive-viewer", scope_type="org"
            ),
            DEVICE,
        )
    token = queued_token(conn, org, row.id)
    withdraw(conn, org_code="FIRST")
    provider = asyncio.run(build_local_identity_provider(conn, settings(conn)))
    with pytest.raises(ProblemError):
        asyncio.run(service.accept(token, InvitationAccept(**BODY), None, provider, DEVICE))
    assert one(conn, "SELECT count(*) FROM identity_membership WHERE org_id = %s", org) == 0


def add_work(conn, org, *, job_state="queued", outbox_locked=False):
    now = datetime.now(UTC)
    with tenant_transaction(conn, Scope(org)):
        job = uuid4()
        conn.execute(
            """INSERT INTO job (id, org_id, kind, payload, state, locked_at, correlation_id)
            VALUES (%s, %s, 'k', '{}', %s, %s, 'c')""",
            (job, org, job_state, now if job_state == "running" else None),
        )
        box = uuid4()
        conn.execute(
            """INSERT INTO outbox (id, org_id, topic, payload, state, locked_at,
            idempotency_key, correlation_id) VALUES (%s, %s, 't', '{}', 'pending', %s, %s, 'c')""",
            (box, org, now if outbox_locked else None, str(box)),
        )
    return job, box


def test_withdraw_dead_letters_only_this_tenants_work(bootstrap_db):
    conn = bootstrap_db
    org = create(conn).org_id
    other = create(conn, code="OTHER", email="other@example.test").org_id
    job, box = add_work(conn, org)
    ojob, obox = add_work(conn, other)
    withdraw(conn, org_code="FIRST")
    with tenant_transaction(conn, Scope(org)):
        assert conn.execute("SELECT state, last_error FROM job WHERE id=%s", (job,)).fetchone() == (
            "dead",
            "tenant withdrawn",
        )
        assert conn.execute(
            "SELECT state, last_error FROM outbox WHERE id=%s", (box,)
        ).fetchone() == ("dead", "tenant withdrawn")
    with tenant_transaction(conn, Scope(other)):
        assert one(conn, "SELECT state FROM job WHERE id=%s", ojob) == "queued"
        assert one(conn, "SELECT state FROM outbox WHERE id=%s", obox) == "pending"


@pytest.mark.parametrize("kwargs", [{"job_state": "running"}, {"outbox_locked": True}])
def test_withdraw_busy_changes_nothing(bootstrap_db, kwargs):
    conn = bootstrap_db
    org = create(conn).org_id
    add_work(conn, org, **kwargs)
    before = snapshot(conn, org)
    with pytest.raises(WithdrawBusy):
        withdraw(conn, org_code="FIRST")
    assert snapshot(conn, org) == before


def test_job_claim_committed_while_withdrawal_waits_is_busy(bootstrap_db):
    conn = bootstrap_db
    org = create(conn).org_id
    job, _ = add_work(conn, org)
    claim = psycopg.connect(connection_url(conn), autocommit=True)
    result = {}

    def run():
        with psycopg.connect(connection_url(conn), autocommit=True) as other:
            try:
                withdraw(other, org_code="FIRST")
            except WithdrawBusy:
                result["busy"] = True

    with claim.transaction():
        with tenant_transaction(claim, Scope(org)):
            claim.execute("SELECT id FROM job WHERE id = %s FOR UPDATE", (job,))
            thread = threading.Thread(target=run)
            thread.start()
            time.sleep(1)  # withdrawal is now waiting on the job row lock
            claim.execute("UPDATE job SET state='running', locked_at=now() WHERE id=%s", (job,))
    thread.join(20)
    claim.close()
    assert result == {"busy": True}
    assert snapshot(conn, org)[0] == 1


# Written out on purpose: dropping a table from BUSINESS_TABLES must fail its case here.
EXPECTED_TABLES = (
    "project",
    "requisition",
    "rfq",
    "purchase_order",
    "ledger_entry",
    "vendor",
    "fixed_asset",
    "import_batch",
    "stock_movement",
    "stock_count",
    "budget_change_request",
    "approval_instance",
    "pending_object",
)


@pytest.mark.parametrize("table", EXPECTED_TABLES)
def test_business_row_refuses_withdrawal(bootstrap_db, table):
    conn = bootstrap_db
    org = create(conn).org_id
    add_session_for = store(conn).issue(admin_id(conn), DEVICE)
    assert add_session_for
    insert_business_row(conn, org, table)
    before = snapshot(conn, org)
    with pytest.raises(WithdrawRefused) as refused:
        withdraw(conn, org_code="FIRST")
    assert refused.value.table == table
    assert snapshot(conn, org) == before and before == (1, 1, 1, 1)


def test_setup_data_does_not_block_withdrawal(bootstrap_db):
    from flo.modules.org.schemas import MasterCreate, OrgUnitCreate
    from flo.modules.org.service import OrgService

    conn = bootstrap_db
    org = create(conn).org_id
    identity = admin_id(conn)
    with tenant_transaction(conn, Scope(org)), correlation_context("setup"):
        svc = OrgService(conn, Scope(org), identity)
        svc.create_unit(OrgUnitCreate(code="BU", name="Business unit", kind="bu"))
        svc.create_master(
            "uom",
            MasterCreate(
                code="BOX",
                name="Box",
                attributes={"dimension": "count"},
                effective_from=date.today(),
            ),
        )
    store(conn).issue(identity, DEVICE)
    assert withdraw(conn, org_code="FIRST") == org


def test_a_legal_hold_refuses_withdrawal_until_released(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    org = create(conn).org_id
    assert store(conn).issue(admin_id(conn), DEVICE)
    deletion.hold(conn, "FIRST", "SECRET-matter")
    before = snapshot(conn, org)
    with pytest.raises(WithdrawHeld):
        withdraw(conn, org_code="first")
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    assert withdraw_main(["withdraw", "--org-code", "FIRST", "--confirm", "FIRST"]) == 3
    err = capsys.readouterr().err
    assert "Refused: FIRST has a legal hold. Release it first." in err and "SECRET" not in err
    assert snapshot(conn, org) == before and before == (1, 1, 1, 1)
    deletion.release(conn, "FIRST")
    assert withdraw(conn, org_code="FIRST") == org


def test_unknown_code(bootstrap_db):
    with pytest.raises(TenantNotFound):
        withdraw(bootstrap_db, org_code="NOPE")


def test_race_insert_blocks_until_withdrawal_commits(bootstrap_db, monkeypatch):
    """Paused after its table locks, withdrawal makes a concurrent project insert wait."""
    from flo.modules.org import provisioning

    conn = bootstrap_db
    org = create(conn).org_id
    url = connection_url(conn)
    locked, go, inserted, result = threading.Event(), threading.Event(), threading.Event(), {}
    real = provisioning.tenant_transaction

    def paused(session, scope):
        locked.set()  # every BUSINESS_TABLES lock is held by now
        assert go.wait(20)
        return real(session, scope)

    monkeypatch.setattr(provisioning, "tenant_transaction", paused)

    def run_withdraw():
        with psycopg.connect(url, autocommit=True) as other:
            result["org"] = withdraw(other, org_code="FIRST")

    def run_insert():
        with psycopg.connect(url, autocommit=True) as other:
            insert_business_row(other, org, "project")
        inserted.set()

    first = threading.Thread(target=run_withdraw)
    first.start()
    assert locked.wait(20)
    second = threading.Thread(target=run_insert)
    second.start()
    assert not inserted.wait(1.5)  # blocked behind withdrawal's SHARE locks
    go.set()
    first.join(20)
    second.join(20)
    assert result["org"] == org and inserted.is_set()
    # the insert committed first this time, so a fresh withdrawal of another tenant is unaffected
    # and a withdrawal that finds the row refuses naming project
    other_org = create(conn, code="LATE", email="late@example.test").org_id
    insert_business_row(conn, other_org, "project")
    with pytest.raises(WithdrawRefused) as refused:
        withdraw(conn, org_code="LATE")
    assert refused.value.table == "project"


# ---- bootstrap: re-provisioning and multi-org administrators (P4, P4b) -----------------------


def test_reprovision_after_withdrawal_reuses_identity(bootstrap_db):
    conn = bootstrap_db
    first = create(conn, code="TYPO")
    identity = admin_id(conn)
    hash_before = one(conn, "SELECT password_hash FROM identity WHERE id = %s", identity)
    withdraw(conn, org_code="TYPO")
    again = create(conn, code="RIGHT")
    assert again.created and again.reused_identity and again.org_id != first.org_id
    assert admin_id(conn) == identity
    assert one(conn, "SELECT password_hash FROM identity WHERE id = %s", identity) == hash_before
    assert (
        scoped_one(
            conn, again.org_id, "SELECT count(*) FROM master_record WHERE org_id = %s", again.org_id
        )
        == 12
    )
    assert not create(conn, code="RIGHT").created


def test_identity_with_live_membership_or_deactivated_conflicts(bootstrap_db):
    conn = bootstrap_db
    create(conn, code="ONE")
    with pytest.raises(BootstrapConflict):
        create(conn, code="TWO")
    assert one(conn, "SELECT count(*) FROM organization_code") == 1
    withdraw(conn, org_code="ONE")
    conn.execute(
        "UPDATE identity SET status = 'deactivated', deactivated_at = now() "
        "WHERE email = 'admin@example.test'"
    )
    with pytest.raises(BootstrapConflict):
        create(conn, code="THREE")
    assert one(conn, "SELECT count(*) FROM organization_code") == 0


def test_multi_org_administrator_rerun_is_noop(bootstrap_db):
    conn = bootstrap_db
    first = create(conn, code="ONE")
    second = create(conn, code="TWO", email="two@example.test")
    conn.execute(
        "INSERT INTO identity_membership (identity_id, org_id) VALUES (%s, %s)",
        (admin_id(conn), second.org_id),
    )
    # Either organization may be the one a single-membership lookup would return: both no-op.
    again = create(conn, code="ONE")
    assert not again.created and again.org_id == first.org_id
    assert create(conn, code="TWO", email="admin@example.test").org_id == second.org_id
    assert one(conn, "SELECT count(*) FROM organization") == 2


def test_concurrent_bootstrap_same_free_identity_only_one_attaches(bootstrap_db):
    conn = bootstrap_db
    create(conn, code="OLD")
    withdraw(conn, org_code="OLD")
    barrier = Barrier(2)

    def attempt(code):
        with psycopg.connect(connection_url(conn), autocommit=True) as other:
            barrier.wait()
            try:
                return create(other, code=code).created
            except BootstrapConflict:
                return "conflict"

    from concurrent.futures import ThreadPoolExecutor

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(attempt, ("NEWA", "NEWB")))
    assert sorted(map(str, outcomes)) == ["True", "conflict"]
    assert one(conn, "SELECT count(*) FROM identity_membership") == 1


# ---- CLI ---------------------------------------------------------------------------------------


def test_withdraw_cli_exits_and_output(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    org = create(conn, code="FIRST").org_id
    base = ["withdraw", "--org-code", "FIRST"]
    assert withdraw_main([*base, "--confirm", "first"]) == 2
    assert snapshot(conn, org)[0] == 1
    assert withdraw_main(["withdraw", "--org-code", "NOPE", "--confirm", "NOPE"]) == 4
    insert_business_row(conn, org, "project")
    assert withdraw_main([*base, "--confirm", "FIRST"]) == 3
    captured = capsys.readouterr()
    assert "business records (project)" in captured.err
    with tenant_transaction(conn, Scope(org)):
        conn.execute("DELETE FROM project WHERE org_id = %s", (org,))
    add_work(conn, org, job_state="running")
    assert withdraw_main([*base, "--confirm", "FIRST"]) == 5
    with tenant_transaction(conn, Scope(org)):
        conn.execute("UPDATE job SET state='done', locked_at=NULL, finished_at=now()")
        conn.execute("UPDATE outbox SET state='dead'")
    assert withdraw_main([*base, "--confirm", "FIRST"]) == 0
    out = capsys.readouterr()
    assert "Withdrawn: FIRST" in out.out
    text = (out.out + out.err + captured.out + captured.err).lower()
    for leak in ("select ", "postgresql://", "traceback", "flo-local"):
        assert leak not in text
    process = subprocess.run(
        [sys.executable, "-m", "flo.modules.org.provisioning", "withdraw", "--org-code", "X"],
        capture_output=True,
        text=True,
    )
    assert process.returncode == 2


# ---- migration -------------------------------------------------------------------------------


def test_migration_up_down_up_preserves_organization(bootstrap_db):
    conn = bootstrap_db
    org = create(conn).org_id
    migration = next(
        m for m in discover_migrations(ROOT / "migrations") if m.revision == "20261209_0134"
    )
    read = "SELECT name, base_currency, created_at FROM organization WHERE id = %s"
    with tenant_transaction(conn, Scope(org)):
        before = conn.execute(read, (org,)).fetchone()
    assert before[0] == "First tenant" and before[2] is not None
    with conn.transaction():
        migration.downgrade(conn)
        migration.upgrade(conn)
    with tenant_transaction(conn, Scope(org)):
        assert conn.execute(read, (org,)).fetchone() == before  # exact created_at survives
        assert one(conn, "SELECT withdrawn_at FROM organization WHERE id = %s", org) is None


def test_bootstrap_cli_prints_reuse_line(bootstrap_db, monkeypatch, capsys):
    from flo.modules.org.bootstrap import main

    conn = bootstrap_db
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_TIME_COST", "1")
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_MEMORY_COST_KIB", "8192")
    monkeypatch.setenv("FLO_BOOTSTRAP_PASSWORD", "disposable bootstrap test passphrase")
    args = ["--org-name", "First", "--admin-email", "admin@example.test", "--org-code"]
    assert main([*args, "TYPO"]) == 0
    withdraw(conn, org_code="TYPO")
    assert main([*args, "RIGHT"]) == 0
    assert "existing password kept" in capsys.readouterr().out


@pytest.mark.parametrize("kind", ["part", "report", "queued"])
def test_a_stored_or_running_export_refuses_withdrawal(bootstrap_db, monkeypatch, capsys, kind):
    """E18-S13 P5: the purge could never find the file once the memberships are gone."""
    conn = bootstrap_db
    org, admin, export = create(conn).org_id, admin_id(conn), uuid4()
    with tenant_transaction(conn, Scope(org)):
        if kind == "report":
            conn.execute(
                "INSERT INTO report_export (org_id, id, requester_id, target_kind, format, "
                "request, status, storage_key) VALUES (%s, %s, %s, 'organization', 'pdf', "
                "'{}', 'done', 'k')",
                (org, export, admin),
            )
        else:
            conn.execute(
                "INSERT INTO tenant_export (org_id, id, requester_id, status) "
                "VALUES (%s, %s, %s, %s)",
                (org, export, admin, "queued" if kind == "queued" else "done"),
            )
            if kind == "part":
                conn.execute(
                    "INSERT INTO tenant_export_part VALUES (%s, %s, 1, 'f.zip', 'k', 1, %s)",
                    (org, export, "0" * 64),
                )
    before = snapshot(conn, org)
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    assert withdraw_main(["withdraw", "--org-code", "FIRST", "--confirm", "FIRST"]) == 3
    assert "Refused: FIRST has a data or report export." in capsys.readouterr().err
    assert snapshot(conn, org) == before
    # What the purge leaves: the rows, without a key.
    conn.execute("UPDATE tenant_export SET status = 'expired'")
    conn.execute("UPDATE tenant_export_part SET storage_key = NULL")
    conn.execute("UPDATE report_export SET status = 'expired', storage_key = NULL")
    assert withdraw(conn, org_code="FIRST") == org


def test_withdrawal_keeps_a_shared_administrators_privileged_count_right(bootstrap_db):
    conn = bootstrap_db
    org = create(conn).org_id
    other = create(conn, code="OTHER", email="other@example.test").org_id
    admin = admin_id(conn)
    add_identity_membership(conn, admin, other)
    auth = IdentityAuthorizationService(conn, Scope(other), admin_id(conn, "other@example.test"))
    with correlation_context("provisioning-test"):
        role = auth.seed_baseline_roles()["organization-administrator"]
        auth.grant_role(admin, role.id, AuthorizationTarget.organization(other))

    def privileged():
        return one(conn, "SELECT privileged_role_grants FROM identity WHERE id = %s", admin)

    assert privileged() == 2
    withdraw(conn, org_code="FIRST")
    assert privileged() == 1
    assert one(conn, "SELECT count(*) FROM user_role WHERE org_id = %s", org) == 0
