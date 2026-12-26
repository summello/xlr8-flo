"""TEN-009, PRIV-003, D-70, D-71 (E30-S04): deleting a withdrawn tenant."""

from __future__ import annotations

import importlib.util
import json
import time
from concurrent.futures import ThreadPoolExecutor
from uuid import UUID, uuid4

import psycopg
import pytest

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.identity import IdentityId
from flo.kernel.logging import correlation_context
from flo.kernel.session.store import RequestDevice
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.identity.invitation import InvitationService
from flo.modules.identity.schemas import InvitationCreate
from flo.modules.identity.service import (
    AuthorizationTarget,
    IdentityAuthorizationService,
    ScopeType,
    add_identity_membership,
)
from flo.modules.org import deletion
from flo.modules.org.provisioning import withdraw
from tests.identity.test_demo_status import PERSON, member_of
from tests.isolation.sweep_world import MemoryStorage
from tests.org.test_bootstrap import ROOT, admin_id, connection_url, create, settings
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_deletion import (
    REASON,
    Broken,
    digest_rows,
    one,
    org_tables,
    run,
    state,
    suspend,
)
from tests.org.test_deletion import delete_args as delete_live_args
from tests.org.test_provisioning import insert_business_row


def age(conn, org):
    """The withdrawal is older than the drain margin."""
    conn.execute(
        "UPDATE tenant_withdrawal SET withdrawn_at = now() - interval '1 hour' WHERE org_id = %s",
        (org,),
    )


def delete_args(org, confirm=None):
    return ("delete", "--org-id", str(org), "--confirm", confirm or str(org), "--reason", REASON)


def revoked_member(conn, org, email="revoked@example.test"):
    """A second person whose only role was granted and revoked again."""
    identity = IdentityId(uuid4())
    conn.execute(
        "INSERT INTO identity (id, email, password_hash) SELECT %s, %s, password_hash "
        "FROM identity LIMIT 1",
        (identity, email),
    )
    add_identity_membership(conn, identity, org)
    with tenant_transaction(conn, Scope(org)), correlation_context("t"):
        role = one(conn, "SELECT id FROM role WHERE org_id = %s AND code = 'executive-viewer'", org)
        access = IdentityAuthorizationService(conn, Scope(org), IdentityId(admin_id(conn)))
        grant = access.grant_role(identity, role, AuthorizationTarget(ScopeType.ORG, org))
        access.revoke_user_role(identity, grant.id)
    return identity


def stored_exports(conn, org, requester):
    """A tenant export part and a report export; withdrawal refuses them, so they come after."""
    export, part_key, report_key = uuid4(), str(uuid4()), str(uuid4())
    with tenant_transaction(conn, Scope(org)):
        conn.execute(
            "INSERT INTO tenant_export (org_id, id, requester_id, status) "
            "VALUES (%s, %s, %s, 'done')",
            (org, export, requester),
        )
        conn.execute(
            "INSERT INTO tenant_export_part (org_id, export_id, n, file_name, storage_key, "
            "size_bytes, sha256) VALUES (%s, %s, 1, 'data-1.zip', %s, 3, %s)",
            (org, export, part_key, "a" * 64),
        )
        conn.execute(
            "INSERT INTO report_export (org_id, id, requester_id, target_kind, format, request, "
            "status, storage_key) VALUES (%s, %s, %s, 'organization', 'pdf', '{}', 'done', %s)",
            (org, uuid4(), requester, report_key),
        )
    return {part_key, report_key}


def person(conn, identity):
    return conn.execute(
        "SELECT email LIKE 'deleted-%%@invalid', status FROM identity WHERE id = %s", (identity,)
    ).fetchone()


def memberships(conn, org):
    return one(conn, "SELECT count(*) FROM identity_membership WHERE org_id = %s", org)


def test_delete_a_withdrawn_tenant_and_resume(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    org = create(conn).org_id
    other = create(conn, "OTHER", "other@example.test").org_id
    admin = admin_id(conn)
    revoked = revoked_member(conn, org)
    member_of(conn, org, other)
    shared = one(conn, "SELECT id FROM identity WHERE email = %s", PERSON)
    shared_before = conn.execute("SELECT * FROM identity WHERE id = %s", (shared,)).fetchone()
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", "A" * 43)
    with correlation_context("t"):
        InvitationService(conn, settings(conn)).issue(
            Scope(org),
            admin,
            InvitationCreate(
                email="invitee@example.test", role_code="executive-viewer", scope_type="org"
            ),
            RequestDevice("203.0.113.0/24", "test"),
        )
    assert run(conn, monkeypatch, "set-retention", "--org-code", "FIRST", "--years", "10") == 0
    with correlation_context("t"):
        withdraw(conn, org_code="FIRST")
    age(conn, org)
    keys = stored_exports(conn, org, admin)
    newcomer = create(conn, "FIRST", "next@example.test").org_id
    with tenant_transaction(conn, Scope(newcomer)):
        newcomer_before = {t: digest_rows(conn, t, newcomer) for t in org_tables(conn)}
    capsys.readouterr()

    assert run(conn, monkeypatch, *delete_args(org), storage=Broken()) == 1
    assert f"resume with --org-id {org}" in capsys.readouterr().err
    assert run(conn, monkeypatch, "resume", "--org-id", str(org), storage=Broken()) == 1
    storage = MemoryStorage()
    storage.objects |= dict.fromkeys(keys, b"zip")
    capsys.readouterr()
    assert run(conn, monkeypatch, "resume", "--org-id", str(org), storage=storage) == 0
    certificate = json.loads(capsys.readouterr().out)["certificate"]

    assert storage.objects == {}
    assert certificate["objects"]["deleted"]["export"] == 2
    assert certificate["code"] == "FIRST" and certificate["completed_at"]
    assert certificate["retention_years"] == 10
    assert person(conn, admin) == (True, "deactivated")
    assert person(conn, revoked) == (True, "deactivated")
    assert conn.execute("SELECT * FROM identity WHERE id = %s", (shared,)).fetchone() == (
        shared_before
    )
    assert memberships(conn, org) == 0 and memberships(conn, other) == 2
    assert one(conn, "SELECT count(*) FROM invitation WHERE org_id = %s", org) == 0
    assert one(conn, "SELECT identity_ids FROM tenant_withdrawal WHERE org_id = %s", org) == []
    with tenant_transaction(conn, Scope(newcomer)):
        assert {t: digest_rows(conn, t, newcomer) for t in org_tables(conn)} == newcomer_before

    assert run(conn, monkeypatch, "certificate", "--org-code", "FIRST") == 0
    assert json.loads(capsys.readouterr().out)["certificate"]["org_id"] == str(org)
    for argv in (
        delete_args(org),
        ("hold", "--org-id", str(org), "--reason", "late"),
        ("release", "--org-id", str(org)),
        ("set-retention", "--org-id", str(org), "--years", "5"),
        ("adopt", "--org-id", str(org)),
    ):
        assert run(conn, monkeypatch, *argv) == 3, argv


def test_hold_and_retention_by_id(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    org = create(conn).org_id
    live = create(conn, "OTHER", "other@example.test").org_id
    withdraw(conn, org_code="FIRST")
    age(conn, org)
    for bad in (str(live), str(uuid4())):
        assert run(conn, monkeypatch, "hold", "--org-id", bad, "--reason", "x") == 3
        assert run(conn, monkeypatch, "release", "--org-id", bad) == 3
        assert run(conn, monkeypatch, "set-retention", "--org-id", bad, "--years", "5") == 3
        assert run(conn, monkeypatch, *delete_args(bad)) == 3
    assert run(conn, monkeypatch, "set-retention", "--org-id", str(org), "--years", "31") == 3
    assert run(conn, monkeypatch, "hold", "--org-id", str(org), "--reason", " ") == 3
    assert run(conn, monkeypatch, "set-retention", "--org-id", str(org), "--years", "12") == 0
    assert run(conn, monkeypatch, "hold", "--org-id", str(org), "--reason", "litigation") == 0
    capsys.readouterr()
    before = state(conn, org)
    assert run(conn, monkeypatch, *delete_args(org)) == 3
    assert "legal hold" in capsys.readouterr().err
    assert state(conn, org) == before and memberships(conn, org) == 0
    assert run(conn, monkeypatch, "release", "--org-id", str(org)) == 0
    assert run(conn, monkeypatch, *delete_args(org)) == 0
    assert one(conn, "SELECT certificate->'retention_years' FROM tenant_deletion") == 12
    assert [
        r[0]
        for r in conn.execute(
            "SELECT action FROM audit_log WHERE org_id = %s AND action LIKE 'org.%%hold%%' "
            "ORDER BY id",
            (org,),
        )
    ] == ["org.legal_hold_set", "org.legal_hold_released"]


@pytest.mark.parametrize("withdrawn_first", [True, False])
def test_a_hold_after_withdrawal_protects_its_people_from_another_deletion(
    bootstrap_db, monkeypatch, withdrawn_first
):
    conn = bootstrap_db
    first = create(conn).org_id
    held = create(conn, "OTHER", "other@example.test").org_id
    member_of(conn, first, held)
    shared = one(conn, "SELECT id FROM identity WHERE email = %s", PERSON)
    before = conn.execute("SELECT * FROM identity WHERE id = %s", (shared,)).fetchone()
    withdraw(conn, org_code="OTHER")
    age(conn, held)
    assert run(conn, monkeypatch, "hold", "--org-id", str(held), "--reason", "litigation") == 0
    if withdrawn_first:
        withdraw(conn, org_code="FIRST")
        age(conn, first)
        args = delete_args(first)
    else:
        suspend(conn, "FIRST")
        args = delete_live_args("FIRST")
    assert run(conn, monkeypatch, *args) == 0
    assert conn.execute("SELECT * FROM identity WHERE id = %s", (shared,)).fetchone() == before

    assert run(conn, monkeypatch, "release", "--org-id", str(held)) == 0
    assert run(conn, monkeypatch, *delete_args(held)) == 0
    assert person(conn, shared) == (True, "deactivated")


@pytest.mark.parametrize("hold_first", [True, False])
def test_a_hold_and_another_deletion_of_a_shared_person_take_turns(
    bootstrap_db, monkeypatch, hold_first
):
    conn = bootstrap_db
    first = create(conn).org_id
    held = create(conn, "OTHER", "other@example.test").org_id
    member_of(conn, first, held)
    shared = one(conn, "SELECT id FROM identity WHERE email = %s", PERSON)
    for code, org in (("FIRST", first), ("OTHER", held)):
        withdraw(conn, org_code=code)
        age(conn, org)
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_TIME_COST", "1")
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_MEMORY_COST_KIB", "8192")
    steps = [
        lambda c: deletion.hold(c, None, "litigation", held),
        lambda c: deletion.delete_withdrawn(c, first, REASON),
    ]
    if not hold_first:
        steps.reverse()
    url = connection_url(conn)
    with (
        psycopg.connect(url, autocommit=True) as one_side,
        psycopg.connect(url, autocommit=True) as other_side,
        ThreadPoolExecutor(1) as pool,
    ):
        with one_side.transaction():
            steps[0](one_side)
            second = pool.submit(steps[1], other_side)
            for _ in range(600):
                waiting = one(
                    conn,
                    "SELECT wait_event_type = 'Lock' FROM pg_stat_activity WHERE pid = %s",
                    other_side.info.backend_pid,
                )
                if waiting or second.done():
                    break
                time.sleep(0.05)
            assert waiting and not second.done()
        second.result(60)
    kept = one(conn, "SELECT email FROM identity WHERE id = %s", shared) == PERSON
    assert kept is hold_first
    assert one(conn, "SELECT legal_hold_reason FROM tenant_withdrawal WHERE org_id = %s", held)


def test_each_refusal_changes_nothing(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    org = create(conn).org_id
    withdraw(conn, org_code="FIRST")

    def refused(*argv, words):
        before = state(conn, org)
        assert run(conn, monkeypatch, *argv) == 3
        assert words in capsys.readouterr().err
        assert state(conn, org) == before and memberships(conn, org) == 0

    refused(*delete_args(org), words="10 minutes")
    age(conn, org)
    refused(*delete_args(org, confirm=str(uuid4())), words="--confirm")
    insert_business_row(conn, org, "vendor")
    refused(*delete_args(org), words="business records: vendor")
    with tenant_transaction(conn, Scope(org)):
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute("DELETE FROM vendor WHERE org_id = %s", (org,))
        conn.execute(
            "INSERT INTO job (id, org_id, kind, payload, state, correlation_id, locked_at) "
            "VALUES (%s, %s, 'x', '{}', 'running', 'c', now())",
            (uuid4(), org),
        )
    # A refusal after the memberships went back rolls them back too.
    refused(*delete_args(org), words="a job is running")
    conn.execute("DELETE FROM job")
    conn.execute("DELETE FROM tenant_withdrawal")
    refused(*delete_args(org), words="no withdrawn organization")


def forget(conn, org: UUID):
    """An organization withdrawn before this story left no record."""
    conn.execute("DELETE FROM tenant_withdrawal WHERE org_id = %s", (org,))


def test_adopt_then_delete(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    org = create(conn).org_id
    admin = admin_id(conn)
    revoked = revoked_member(conn, org)
    # Someone who acted here and never held a role is known only from the audit log.
    acted = IdentityId(uuid4())
    conn.execute(
        "INSERT INTO identity (id, email, password_hash) SELECT %s, 'acted@example.test', "
        "password_hash FROM identity LIMIT 1",
        (acted,),
    )
    with tenant_transaction(conn, Scope(org)), correlation_context("t"):
        audit_event(
            conn,
            Scope(org),
            actor=AuditActor(ActorKind.USER, acted),
            action="org.viewed",
            target_type="organization",
            target_id=org,
        )
    assert run(conn, monkeypatch, "set-retention", "--org-code", "FIRST", "--years", "10") == 0
    live = create(conn, "OTHER", "other@example.test").org_id
    withdraw(conn, org_code="FIRST")
    forget(conn, org)
    args = ("adopt", "--org-id", str(org))
    for bad in (str(live), str(uuid4())):
        assert run(conn, monkeypatch, "adopt", "--org-id", bad) == 3
    # Each half of the refusal alone: withdrawn with no audit row, then an audit row but live.
    flag = "UPDATE organization SET withdrawn_at = %s WHERE id = %s"
    withdrawn_at = one(conn, "SELECT withdrawn_at FROM organization WHERE id = %s", org)
    conn.execute(flag, (withdrawn_at, live))
    assert run(conn, monkeypatch, "adopt", "--org-id", str(live)) == 3
    conn.execute(flag, (None, live))
    conn.execute(flag, (None, org))
    assert run(conn, monkeypatch, *args) == 3
    conn.execute(flag, (withdrawn_at, org))
    assert one(conn, "SELECT count(*) FROM tenant_withdrawal") == 0
    assert run(conn, monkeypatch, *args) == 0
    code, years, held, people = conn.execute(
        "SELECT code, retention_years, legal_hold_reason, identity_ids FROM tenant_withdrawal"
    ).fetchone()
    assert (code, years, held) == ("FIRST", 10, None)
    assert set(people) == {admin, revoked, acted}
    capsys.readouterr()
    assert run(conn, monkeypatch, *args) == 3  # already recorded
    assert "tenant_withdrawal" in capsys.readouterr().err
    age(conn, org)
    assert run(conn, monkeypatch, *delete_args(org)) == 0
    assert person(conn, admin) == person(conn, revoked) == (True, "deactivated")
    forget(conn, org)
    capsys.readouterr()
    assert run(conn, monkeypatch, *args) == 3  # already deleted
    assert "tenant_deletion" in capsys.readouterr().err


def test_migration_down_and_up(bootstrap_db):
    conn = bootstrap_db
    create(conn)
    path = ROOT / "migrations/20261219_0149_tenant_withdrawal.py"
    spec = importlib.util.spec_from_file_location("m0149", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    before = conn.execute("SELECT code, org_id, retention_years FROM organization_code").fetchall()
    migration.downgrade(conn)
    assert one(conn, "SELECT to_regclass('tenant_withdrawal')") is None
    migration.upgrade(conn)
    assert (
        conn.execute("SELECT code, org_id, retention_years FROM organization_code").fetchall()
        == before
    )
