"""TEN-009, PRIV-002, PRIV-003, PRIV-006, AUD-008, D-70 (E18-S08): tenant deletion."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import re
import threading
from collections.abc import Callable
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
from psycopg import sql

from flo.api.health import app
from flo.kernel.errors import ProblemError
from flo.kernel.identity.local import build_local_identity_provider
from flo.kernel.identity.reset import PasswordResetService
from flo.kernel.jobs.queue import JobQueue, WorkerJobQueue
from flo.kernel.logging import correlation_context
from flo.kernel.outbox.store import IdentityInactive, IdentityOutboxStore, OutboxStore
from flo.kernel.session.store import RequestDevice
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.budget.reconcile import reconcile_org
from flo.modules.identity.service import add_identity_membership
from flo.modules.ops import retention_map
from flo.modules.org import deletion
from tests.identity.test_demo_status import PERSON, member_of
from tests.isolation.sweep_world import (
    A_EMAIL,
    MemoryStorage,
    browser,
    build_world,
    load_ids,
    seed_extra,
)
from tests.isolation.test_real_sessions import login
from tests.org.test_bootstrap import ROOT, connection_url, create, mfa, settings
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401

DEVICE = RequestDevice("203.0.113.0/24", "test")
REASON = "contract ended"
PASSWORD = "disposable bootstrap test passphrase"


def one(conn, query, *params):
    return conn.execute(query, params).fetchone()[0]


def suspend(conn, code, ended_for=timedelta(days=1)):
    conn.execute(
        "UPDATE organization_code SET suspended_at = now() - %s - interval '30 days' "
        "WHERE code = %s",
        (ended_for, code),
    )


def digest_rows(conn, table, org):
    query = sql.SQL(
        "SELECT md5(coalesce(string_agg(t::text, '|' ORDER BY t::text), '')) FROM {} t "
        "WHERE org_id = %s"
    ).format(sql.Identifier(table))
    return one(conn, query, org)


def org_tables(conn):
    return [
        r[0]
        for r in conn.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_attribute a ON a.attrelid = c.oid "
            "WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r','p') "
            "AND NOT c.relispartition AND a.attname = 'org_id' ORDER BY 1"
        ).fetchall()
    ]


# ---- the map and the checked-in periods ------------------------------------------------------


def test_every_tenant_table_is_classified_and_a_planted_one_fails_the_gate(bootstrap_db):
    conn = bootstrap_db
    assert retention_map.unclassified(conn) == []
    # signup_token has no org_id and no identity reference, so discovery would not miss it
    assert retention_map.RETENTION["signup_token"] == retention_map.RETENTION["signup_request"]
    conn.execute("CREATE TABLE planted_tenant (org_id uuid)")
    conn.execute("CREATE TABLE planted_person (who uuid REFERENCES identity (id))")
    conn.execute("ALTER TABLE vendor_contact RENAME COLUMN phone TO telephone")
    assert retention_map.unclassified(conn) == [
        "unclassified table: planted_person",
        "unclassified table: planted_tenant",
        "missing column: vendor_contact.phone",
    ]


# Retained tables whose trigger pins some columns or checks overlap, and leaves text editable.
PARTLY_PINNED = {
    "approval_delegation",
    "approval_instance",
    "fiscal_period",
    "fixed_asset",
    "project",
}


def unlisted_immutable(conn):
    guarded = conn.execute(
        "SELECT DISTINCT c.relname FROM pg_trigger t JOIN pg_class c ON c.oid = t.tgrelid "
        "WHERE NOT t.tgisinternal AND NOT c.relispartition "
        "AND t.tgtype & 1 = 1 AND t.tgtype & 2 = 2 AND t.tgtype & 16 = 16"  # row, before, update
    ).fetchall()
    kept = {t for (t,) in guarded if retention_map.RETENTION.get(t) == retention_map.RETAIN}
    return kept - set(retention_map.APPEND_ONLY) - PARTLY_PINNED


def test_the_certificate_names_every_table_whose_rows_cannot_change(bootstrap_db):
    """E18-S14 P6: the list published as `append_only_retained` follows the triggers."""
    conn = bootstrap_db
    assert unlisted_immutable(conn) == set()
    conn.execute(
        "CREATE TRIGGER planted BEFORE UPDATE ON vendor_document "
        "FOR EACH ROW EXECUTE FUNCTION raise_append_only()"
    )
    assert unlisted_immutable(conn) == {"vendor_document"}


def test_backup_periods_match_the_workflow_and_the_setup_guide():
    days = retention_map.BACKUP_RETENTION_DAYS
    workflow = (ROOT / ".github/workflows/backup.yml").read_text()
    found = dict(re.findall(r'\.p == "db/(daily|monthly)/" and \.d == (\d+)', workflow))
    assert found == {"daily": str(days["db_daily"]), "monthly": str(days["db_monthly"])}
    setup = (ROOT / "infra/SETUP.md").read_text()
    rule = re.search(r"`attachments/` expire (\d+) days", setup)
    assert rule is not None and int(rule[1]) == days["attachments"] == days["db_monthly"]


def test_migration_down_and_up_keeps_the_registry(bootstrap_db):
    conn = bootstrap_db
    create(conn)
    path = ROOT / "migrations/20261219_0147_tenant_deletion.py"
    spec = importlib.util.spec_from_file_location("m0147", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    before = conn.execute("SELECT code, org_id, created_at FROM organization_code").fetchall()
    migration.downgrade(conn)
    assert one(conn, "SELECT to_regclass('tenant_deletion')") is None
    migration.upgrade(conn)
    assert (
        conn.execute("SELECT code, org_id, created_at FROM organization_code").fetchall() == before
    )
    assert one(conn, "SELECT retention_years FROM organization_code") == 8


# ---- preconditions and operator settings -----------------------------------------------------


def run(conn, monkeypatch, *argv, storage=None):
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_TIME_COST", "1")
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_MEMORY_COST_KIB", "8192")
    return deletion.main(list(argv), storage=storage or MemoryStorage())


def state(conn, org):
    return (
        conn.execute("SELECT * FROM organization_code ORDER BY code").fetchall(),
        conn.execute("SELECT * FROM identity ORDER BY email").fetchall(),
        {t: digest_rows(conn, t, org) for t in org_tables(conn)},
    )


def delete_args(code="FIRST", confirm=None):
    return ("delete", "--org-code", code, "--confirm", confirm or code, "--reason", REASON)


def test_each_unmet_precondition_exits_3_and_changes_nothing(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    org = create(conn).org_id

    def refused(*argv, words):
        before = state(conn, org)
        assert run(conn, monkeypatch, *argv) == 3
        assert words in capsys.readouterr().err
        assert state(conn, org) == before

    refused(*delete_args(), words="not suspended")
    suspend(conn, "FIRST", ended_for=timedelta(days=-1))
    refused(*delete_args(), words="10 minutes")
    suspend(conn, "FIRST", ended_for=timedelta(minutes=5))  # P20: ended, but not drained
    refused(*delete_args(), words="10 minutes")
    suspend(conn, "FIRST")
    refused(*delete_args(confirm="SECOND"), words="--confirm")
    refused(*delete_args("NOPE"), words="no organization")
    assert run(conn, monkeypatch, "hold", "--org-code", "FIRST", "--reason", "litigation") == 0
    refused(*delete_args(), words="legal hold")
    assert run(conn, monkeypatch, "release", "--org-code", "FIRST") == 0

    with tenant_transaction(conn, Scope(org)):
        conn.execute(
            "INSERT INTO job (id, org_id, kind, payload, state, correlation_id, locked_at) "
            "VALUES (%s, %s, 'x', '{}', 'running', 'c', now())",
            (uuid4(), org),
        )
    refused(*delete_args(), words="a job is running")
    conn.execute("DELETE FROM job")
    with tenant_transaction(conn, Scope(org)):
        conn.execute(
            "INSERT INTO outbox (id, org_id, topic, payload, idempotency_key, correlation_id, "
            "locked_at) VALUES (%s, %s, 'email', '{}', 'k', 'c', now())",
            (uuid4(), org),
        )
    refused(*delete_args(), words="email is being sent")
    conn.execute("DELETE FROM outbox")
    identity = one(conn, "SELECT id FROM identity")
    conn.execute(
        "INSERT INTO outbox (id, identity_id, topic, payload, idempotency_key, correlation_id, "
        "locked_at, expires_at) VALUES (%s, %s, 'email', '{}', 'r', 'c', now(), "
        "now() + interval '1 hour')",
        (uuid4(), identity),
    )
    refused(*delete_args(), words="email is being sent")
    conn.execute("DELETE FROM outbox")
    signup = uuid4()  # a second signup link for the same address, still being sent
    conn.execute(
        "INSERT INTO signup_request (id, email, full_name, company, terms_version, created_at, "
        "last_sent_at, expires_at) VALUES (%s, 'Admin@example.test', 'S', 'Co', '1', now(), "
        "now(), now() + interval '1 hour')",
        (signup,),
    )
    conn.execute(
        "INSERT INTO outbox (id, signup_id, topic, payload, idempotency_key, correlation_id, "
        "locked_at, expires_at) VALUES (%s, %s, 'email', '{}', 's', 'c', now(), "
        "now() + interval '1 hour')",
        (uuid4(), signup),
    )
    refused(*delete_args(), words="email is being sent")
    assert one(conn, "SELECT count(*) FROM signup_request") == 1


def test_rows_that_appear_behind_the_sweep_abort_the_deletion(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    org = create(conn).org_id
    suspend(conn, "FIRST")
    real = deletion._sweep

    def sweep_then_insert(connection, org_id, counts):
        real(connection, org_id, counts)
        connection.execute(
            "INSERT INTO mau_day (org_id, identity_id, day) "
            "SELECT %s, id, current_date FROM identity LIMIT 1",
            (org_id,),
        )

    monkeypatch.setattr(deletion, "_sweep", sweep_then_insert)
    before = state(conn, org)
    assert run(conn, monkeypatch, *delete_args()) == 3
    assert "mau_day" in capsys.readouterr().err
    assert state(conn, org) == before


def test_set_retention_changes_one_row_and_refuses_bad_values(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    create(conn)
    create(conn, "SECOND", "other@example.test")

    def rows():
        return conn.execute(
            "SELECT code, retention_years FROM organization_code ORDER BY code"
        ).fetchall()

    args = ("set-retention", "--org-code", "FIRST", "--years")
    assert run(conn, monkeypatch, *args, "10") == 0
    assert rows() == [("FIRST", 10), ("SECOND", 8)]
    for bad in ("0", "31"):
        assert run(conn, monkeypatch, *args, bad) == 3
    assert run(conn, monkeypatch, "set-retention", "--org-code", "NOPE", "--years", "5") == 3
    assert rows() == [("FIRST", 10), ("SECOND", 8)]


# ---- resume, certificates --------------------------------------------------------------------


class Broken(MemoryStorage):
    def delete(self, key):
        raise RuntimeError("storage is down")


def test_resume_after_failed_object_deletion_and_two_tombstones_of_one_code(
    bootstrap_db, monkeypatch, capsys
):
    conn = bootstrap_db
    first = create(conn).org_id
    with tenant_transaction(conn, Scope(first)):
        admin = one(conn, "SELECT id FROM identity")
        export_key = str(uuid4())
        conn.execute(
            "INSERT INTO tenant_export (org_id, id, requester_id, status) "
            "VALUES (%s, %s, %s, 'done')",
            (first, export := uuid4(), admin),
        )
        conn.execute(
            "INSERT INTO tenant_export_part (org_id, export_id, n, file_name, storage_key, "
            "size_bytes, sha256) VALUES (%s, %s, 1, 'data-1.zip', %s, 3, %s)",
            (first, export, export_key, "a" * 64),
        )
    conn.execute("CREATE TABLE audit_log_2020_01 (LIKE audit_log INCLUDING DEFAULTS)")
    conn.execute("INSERT INTO audit_log_2020_01 SELECT * FROM audit_log")
    suspend(conn, "FIRST")

    assert run(conn, monkeypatch, *delete_args(), storage=Broken()) == 1
    assert f"resume with --org-id {first}" in capsys.readouterr().err
    pending = one(conn, "SELECT certificate->'objects'->'pending' FROM tenant_deletion")
    assert pending == [{"kind": "export", "key": export_key}]
    # The pending certificate already counts the deletion's own audit row.
    counted = "SELECT certificate->'tables'->'retained'->'audit_log' FROM tenant_deletion"
    audited = "SELECT count(*) FROM audit_log WHERE org_id = %s"
    assert one(conn, counted) == one(conn, audited, first)
    # So it does a month detached from the log, before anything is resumed (E30-S13 P2).
    detached = "SELECT certificate->'tables'->'retained'->'audit_log_2020_01' FROM tenant_deletion"
    months = one(conn, "SELECT count(*) FROM audit_log_2020_01 WHERE org_id = %s", first)
    assert one(conn, detached) == months > 0

    # The code is free again, and resume reaches the old tombstone only.
    second = create(conn, "FIRST", "next@example.test").org_id
    with tenant_transaction(conn, Scope(second)):
        newcomer = {t: digest_rows(conn, t, second) for t in org_tables(conn)}
    storage = MemoryStorage()
    storage.objects[export_key] = b"zip"
    assert run(conn, monkeypatch, "resume", "--org-id", str(first), storage=storage) == 0
    assert storage.objects == {}
    printed = json.loads(capsys.readouterr().out)
    certificate = printed["certificate"]
    assert certificate["objects"] == {
        "pending": [],
        "deleted": {"attachment": 0, "export": 1, "import": 0, "unfinished": 0},
        "retained": {"attachment": 0},
    }
    assert certificate["org_id"] == str(first) and certificate["completed_at"]
    stored, sha = conn.execute(
        "SELECT certificate, certificate_sha256 FROM tenant_deletion"
    ).fetchone()
    assert stored == certificate and deletion.digest(stored) == sha == printed["sha256"]
    assert stored["tables"]["retained"]["audit_log"] == one(conn, audited, first)
    stored["tables"]["deleted"]["identity_membership"] += 1
    assert deletion.digest(stored) != sha
    with tenant_transaction(conn, Scope(second)):
        assert {t: digest_rows(conn, t, second) for t in org_tables(conn)} == newcomer
    assert run(conn, monkeypatch, "resume", "--org-id", str(first)) == 3  # nothing pending

    suspend(conn, "FIRST")
    assert run(conn, monkeypatch, *delete_args()) == 0
    capsys.readouterr()
    assert run(conn, monkeypatch, "certificate", "--org-code", "FIRST") == 0
    out = capsys.readouterr()
    assert json.loads(out.out)["certificate"]["org_id"] == str(second)
    assert str(first) in out.err
    args = ("certificate", "--org-code", "FIRST", "--org-id", str(first))
    assert run(conn, monkeypatch, *args) == 0
    assert json.loads(capsys.readouterr().out)["certificate"]["org_id"] == str(first)
    # P5/AUD-008: each read is audited, against the tombstone that was selected.
    assert conn.execute(
        "SELECT org_id, actor_kind FROM audit_log WHERE action = 'org.certificate_read' "
        "ORDER BY occurred_at"
    ).fetchall() == [(second, "system"), (first, "system")]


# ---- the whole tenant ------------------------------------------------------------------------

# Append-only tables, plus the rows the decisions keep verbatim (P16, P19, free text of notes).
RESIDUAL = set(retention_map.APPEND_ONLY) | {"custom_field_value", "note"}


def personal_hits(conn, patterns):
    """(table, pattern) for every row outside the accepted residual that holds a marker."""
    tables = conn.execute(
        "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
        "AND relkind IN ('r','p') AND NOT relispartition"
    ).fetchall()
    hits = set()
    for (table,) in tables:
        if table in RESIDUAL:
            continue
        text = "t::text"
        if table == "purchase_order":
            text = (
                f"CASE WHEN {retention_map.PO_ISSUED} THEN (to_jsonb(t) - 'recipients')::text "
                "ELSE t::text END"
            )
        for pattern in patterns:
            query = f"SELECT 1 FROM {table} t WHERE {text} ILIKE %s LIMIT 1"  # noqa: S608
            if conn.execute(query, (f"%{pattern}%",)).fetchone():
                hits.add((table, pattern))
    return sorted(hits)


def import_batch(conn, org, admin):
    batch = uuid4()
    conn.execute(
        "INSERT INTO import_batch (id, org_id, template, template_version, uploader_id, "
        "file_sha256) VALUES (%s, %s, 't', 1, %s, %s)",
        (batch, org, admin, "a" * 64),
    )
    return str(batch)


def vendor_identifier(conn, org):
    """A raw row: the vendor itself does not matter to the sweep."""
    with tenant_transaction(conn, Scope(org)):
        conn.execute("SET LOCAL session_replication_role = replica")
        conn.execute(
            "INSERT INTO vendor_identifier (org_id, vendor_id, type_code, value_normalised) "
            "VALUES (%s, %s, 'TAX', 'PERSONAL-TAXID')",
            (org, uuid4()),
        )


def identifiers(conn, org):
    return one(conn, "SELECT count(*) FROM vendor_identifier WHERE org_id = %s", org)


def test_import_files_and_vendor_identifiers_go_and_resume_finishes(
    bootstrap_db, monkeypatch, capsys
):
    conn = bootstrap_db
    first = create(conn).org_id
    second = create(conn, "SECOND", "other@example.test").org_id
    keys, unfinished = {}, {}
    for org, email in ((first, "admin@example.test"), (second, "other@example.test")):
        admin = one(conn, "SELECT id FROM identity WHERE email = %s", email)
        with tenant_transaction(conn, Scope(org)):
            keys[org] = import_batch(conn, org, admin)
            unfinished[org] = str(uuid4())
            conn.execute(
                "INSERT INTO pending_object (storage_key, org_id) VALUES (%s, %s)",
                (unfinished[org], org),
            )
        vendor_identifier(conn, org)
    suspend(conn, "FIRST")

    assert run(conn, monkeypatch, *delete_args(), storage=Broken()) == 1
    pending = one(conn, "SELECT certificate->'objects'->'pending' FROM tenant_deletion")
    assert pending == [
        {"kind": "import", "key": keys[first]},
        {"kind": "unfinished", "key": unfinished[first]},
    ]
    assert [str(k) for (k,) in conn.execute("SELECT storage_key FROM pending_object")] == [
        unfinished[second]
    ]
    storage = MemoryStorage()
    storage.objects |= {keys[first]: b"mine", keys[second]: b"theirs", unfinished[first]: b"cut"}
    capsys.readouterr()
    assert run(conn, monkeypatch, "resume", "--org-id", str(first), storage=storage) == 0
    certificate = json.loads(capsys.readouterr().out)["certificate"]
    assert storage.objects == {keys[second]: b"theirs"}
    assert certificate["objects"]["deleted"]["import"] == 1
    assert certificate["objects"]["deleted"]["unfinished"] == 1
    assert certificate["objects"]["pending"] == []
    assert certificate["tables"]["deleted"]["vendor_identifier"] == 1
    assert (identifiers(conn, first), identifiers(conn, second)) == (0, 1)


def seed_personal(world):
    """Personal markers and keyed rows the demo seed does not make. Returns (kept, gone) keys."""
    conn, org, storage = world.conn, world.a_org, world.storage
    admin = one(conn, "SELECT id FROM identity WHERE email = %s", A_EMAIL)
    conn.execute(
        "UPDATE identity SET display_name = 'PERSONAL-name', time_zone = 'Asia/Kolkata', "
        "theme = 'dark' WHERE email LIKE 'demo.%%'"
    )
    export_key, part_key = str(uuid4()), str(uuid4())
    storage.objects |= {export_key: b"report", part_key: b"archive"}
    with tenant_transaction(conn, Scope(org)):
        conn.execute(
            "UPDATE report_export SET status = 'done', storage_key = %s, file_name = 'r.csv', "
            "size_bytes = 6, rows = 1, finished_at = now(), expires_at = now() + interval '1 day' "
            "WHERE org_id = %s",
            (export_key, org),
        )
        conn.execute(
            "UPDATE tenant_export_part SET storage_key = %s WHERE org_id = %s", (part_key, org)
        )
        conn.execute(
            "INSERT INTO feedback (id, org_id, identity_id, route, correlation_id, message) "
            "VALUES (%s, %s, %s, '/', 'c', 'PERSONAL-feedback')",
            (uuid4(), org, admin),
        )
        conn.execute(
            "INSERT INTO user_grid_preference (org_id, user_id, grid_id, preferences) "
            "VALUES (%s, %s, 'g', '{}')",
            (org, admin),
        )
        conn.execute(
            "INSERT INTO vendor_sensitive (org_id, vendor_id, tax_id, tax_id_country, "
            "bank_account_name, bank_account_number, bank_routing) "
            "SELECT org_id, id, 'PERSONAL-tax', 'IN', 'PERSONAL-holder', 'PERSONAL-account', "
            "'PERSONAL-routing' FROM vendor WHERE org_id = %s ORDER BY id LIMIT 1 "
            "ON CONFLICT (org_id, vendor_id) DO UPDATE SET tax_id = EXCLUDED.tax_id, "
            "bank_account_name = EXCLUDED.bank_account_name, "
            "bank_account_number = EXCLUDED.bank_account_number, "
            "bank_routing = EXCLUDED.bank_routing",
            (org,),
        )
        # A draft RFQ-style document attachment that is not evidence: it must go.
        loose = str(uuid4())
        storage.objects[loose] = b"loose"
        attachment = uuid4()
        conn.execute(
            "INSERT INTO attachment (id, org_id, document_type, document_id, created_by) "
            "VALUES (%s, %s, 'requisition', %s, %s)",
            (attachment, org, uuid4(), admin),
        )
        conn.execute(
            "INSERT INTO attachment_version (id, org_id, attachment_id, version, "
            "original_filename, display_name, storage_key, media_type, size_bytes, sha256, "
            "scan_status, uploaded_by) "
            "VALUES (%s, %s, %s, 1, 'a.txt', 'a.txt', %s, 'text/plain', 5, %s, 'clean', %s)",
            (uuid4(), org, attachment, loose, "a" * 64, admin),
        )
    keys = conn.execute(
        "SELECT v.storage_key, a.document_type FROM attachment_version v "
        "JOIN attachment a ON a.id = v.attachment_id WHERE v.org_id = %s",
        (org,),
    ).fetchall()
    for key, _ in keys:
        storage.objects.setdefault(key, b"seeded")
    kept = {k for k, kind in keys if kind in deletion.KEPT_ATTACHMENTS}
    gone = {k for k, kind in keys if kind not in deletion.KEPT_ATTACHMENTS}
    return kept, gone | {export_key, part_key}


def test_deleting_a_full_tenant(migrated_template, monkeypatch):
    with build_world(migrated_template, monkeypatch) as world:
        load_ids(world)
        asyncio.run(seed_extra(app, world))
        conn, a, b = world.conn, world.a_org, world.b_org
        kept, gone = seed_personal(world)
        member_of(conn, a, b)  # one person in both
        admin = one(conn, "SELECT id FROM identity WHERE email = %s", A_EMAIL)

        referenced, loose = [
            r[0]
            for r in conn.execute(
                "SELECT id FROM auth_session WHERE identity_id = %s ORDER BY created_at", (admin,)
            ).fetchall()
        ][:1] + [uuid4()]
        conn.execute(
            "INSERT INTO auth_session SELECT (jsonb_populate_record(s, jsonb_build_object("
            "'id', %s::uuid, 'token_hash', md5(random()::text) || md5(random()::text)))).* "
            "FROM auth_session s WHERE id = %s",
            (loose, referenced),
        )
        conn.execute(
            "INSERT INTO session_security_event (session_id, identity_id, event_type, "
            "occurred_at, ip_prefix, user_agent) "
            "VALUES (%s, %s, 'revoked_token_reuse', now(), '203.0.113.0/24', 'test')",
            (referenced, admin),
        )
        with correlation_context("t"):
            PasswordResetService(conn, settings(conn)).request_reset(A_EMAIL, DEVICE)
        assert one(conn, "SELECT count(*) FROM password_reset WHERE used_at IS NULL") == 1
        conn.execute(
            "INSERT INTO identity_external (id, identity_id, provider, subject) "
            "VALUES (%s, %s, 'google', '1')",
            (uuid4(), admin),
        )
        conn.execute(
            "INSERT INTO oidc_login (state_hash, browser_hash, nonce, code_verifier, purpose, "
            "identity_id, expires_at) VALUES ('s', 'b', 'n', 'v', 'link', %s, now())",
            (admin,),
        )

        emails = [
            r[0]
            for r in conn.execute(
                "SELECT email FROM identity JOIN identity_membership m ON m.identity_id = id "
                "WHERE m.org_id = %s AND email <> %s",
                (a, PERSON),
            ).fetchall()
        ]
        emails += [
            r[0]
            for r in conn.execute(
                "SELECT email FROM vendor_contact WHERE org_id = %s "
                "UNION SELECT email FROM invitation WHERE org_id = %s "
                "UNION SELECT email_normalised FROM email_suppression WHERE org_id = %s",
                (a, a, a),
            ).fetchall()
        ]
        contact_names = [
            r[0] for r in conn.execute("SELECT name FROM vendor_contact WHERE org_id = %s", (a,))
        ]
        markers = [*emails, *contact_names, "PERSONAL-"]
        assert personal_hits(conn, markers)  # the scan can see them

        money = (
            "ledger_entry",
            "ledger_evidence",
            "project_balance",
            "po_line",
            "approval_decision",
        )
        before_money = {t: digest_rows(conn, t, a) for t in money}
        before_b = {
            t: digest_rows(conn, t, b) for t in org_tables(conn) if t != "identity_membership"
        }
        issued = conn.execute(
            f"SELECT id, recipients FROM purchase_order WHERE org_id = %s AND "  # noqa: S608
            f"{retention_map.PO_ISSUED}",
            (a,),
        ).fetchall()
        sent = one(conn, "SELECT count(*) FROM po_transmission WHERE org_id = %s", a)
        if not sent:
            po = issued[0][0]
            with tenant_transaction(conn, Scope(a)):
                conn.execute(
                    "INSERT INTO po_transmission (org_id, id, po_id, version, attempt, "
                    "recipient_name, recipient_email, template_version, result, created_by) "
                    "VALUES (%s, %s, %s, 1, 1, %s, %s, 'v1', 'address_suppressed', %s)",
                    (a, uuid4(), po, contact_names[0], emails[-1], admin),
                )
            sent = 1
        shared_views = one(conn, "SELECT count(*) FROM shared_view WHERE org_id = %s", a)

        imports = one(conn, "SELECT count(*) FROM import_batch WHERE org_id = %s", a)
        suspend(conn, "DEMO")
        with correlation_context("t"):
            org_id = deletion.delete(conn, "DEMO", REASON)
        certificate = deletion.resume(conn, world.storage, org_id)

        # money, audit and the other tenant
        assert {t: digest_rows(conn, t, a) for t in money} == before_money
        after_b = {
            t: digest_rows(conn, t, b) for t in org_tables(conn) if t != "identity_membership"
        }
        assert after_b == before_b
        with correlation_context("t"):
            run_id = reconcile_org(conn, Scope(a))
        assert one(conn, "SELECT drift_rows FROM reconcile_run WHERE id = %s", run_id) == 0

        for table, rule in retention_map.RETENTION.items():
            if rule in (retention_map.DELETE, retention_map.BY_SERVICE):
                left = f"SELECT count(*) FROM {table} WHERE org_id = %s"  # noqa: S608
                assert one(conn, left, a) == 0, table
        assert personal_hits(conn, markers) == []
        assert set(world.storage.objects) >= kept and not set(world.storage.objects) & gone
        assert certificate["objects"]["deleted"] == {
            "attachment": len(gone) - 2,
            "export": 2,
            "import": imports,
            "unfinished": 0,
        }
        assert certificate["objects"]["retained"] == {"attachment": len(kept)}
        assert kept and one(
            conn,
            "SELECT count(*) FROM attachment WHERE org_id = %s AND deleted_at IS NULL",
            a,
        ) == len(kept)

        # P16 and P14
        for po, recipients in issued:
            assert (
                one(conn, "SELECT recipients FROM purchase_order WHERE id = %s", po) == recipients
            )
        unissued = conn.execute(
            f"SELECT recipients FROM purchase_order WHERE org_id = %s AND NOT "  # noqa: S608
            f"{retention_map.PO_ISSUED}",
            (a,),
        ).fetchall()
        entries = [e for (rows,) in unissued for e in rows]
        assert entries and all(
            e["name"] == "Deleted contact" and e["email"].endswith("@invalid") and e["contact_id"]
            for e in entries
        )
        assert len({e["email"] for e in entries}) == len(entries)
        assert conn.execute(
            "SELECT DISTINCT recipient_name, recipient_email LIKE 'deleted-%%@invalid' "
            "FROM po_transmission WHERE org_id = %s",
            (a,),
        ).fetchall() == [("Deleted contact", True)]

        # identities, sessions, shared views
        assert conn.execute(
            "SELECT status, display_name, time_zone, theme, onboarding_tour, "
            "email LIKE 'deleted-%%@invalid', privileged_role_grants FROM identity WHERE id = %s",
            (admin,),
        ).fetchone() == ("deactivated", None, None, "system", "pending", True, 0)
        for table in ("mfa_factor", "identity_external", "oidc_login"):
            left = f"SELECT count(*) FROM {table} WHERE identity_id = %s"  # noqa: S608
            assert one(conn, left, admin) == 0, table
        assert one(conn, "SELECT count(*) FROM password_reset WHERE used_at IS NULL") == 0
        assert one(conn, "SELECT count(*) FROM auth_session WHERE id = %s", loose) == 0
        assert one(conn, "SELECT revoked_at FROM auth_session WHERE id = %s", referenced)
        assert one(conn, "SELECT count(*) FROM shared_view WHERE org_id = %s", a) == shared_views
        tables = certificate["tables"]
        assert tables["retained"]["shared_view"] == shared_views >= 1
        assert tables["retained"]["auth_session"] >= 1 and tables["deleted"]["auth_session"] >= 1
        assert tables["retained"]["attachment"] >= len(kept)
        assert tables["retained"]["purchase_order.recipients"] == len(issued)
        assert tables["deleted"]["user_grid_preference"] == 1
        assert tables["deidentified"]["po_transmission"] == sent
        for name in ("note", "note_revision", "custom_field_value", "custom_field_definition"):
            assert name in tables["retained"]
        assert not [m for m in markers if m.lower() in json.dumps(certificate).lower()]
        assert tables["deidentified"]["vendor_sensitive"] >= 1
        audited = "SELECT count(*) FROM audit_log WHERE org_id = %s"
        assert tables["retained"]["audit_log"] == one(conn, audited, a)
        assert conn.execute(
            "SELECT DISTINCT actor_kind, reason FROM audit_log "
            "WHERE org_id = %s AND action = 'user_role.revoke'",
            (a,),
        ).fetchall() == [("system", REASON)]

        async def shared_person_signs_in():
            async with browser(app) as client:
                await login(client, PERSON, enroll=False)
                return (await client.get("/api/v1/auth/me")).status_code

        assert asyncio.run(shared_person_signs_in()) == 200
        assert one(conn, "SELECT status FROM identity WHERE email = %s", PERSON) == "active"


# ---- races (each racer runs while the deletion is paused inside its transaction) --------------


@contextmanager
def deleting(conn, monkeypatch, code="FIRST"):
    """Run `delete` on its own connection, held just before commit until the block ends."""
    paused, go = threading.Event(), threading.Event()
    real = deletion._sweep
    failures: list[BaseException] = []

    def pause(connection, org_id, counts):
        real(connection, org_id, counts)
        if threading.current_thread().name == f"delete-{code}":
            paused.set()
            assert go.wait(30)

    def work():
        try:
            with (
                psycopg.connect(connection_url(conn), autocommit=True) as own,
                correlation_context("t"),
            ):
                deletion.delete(own, code, REASON)
        except Exception as exc:
            failures.append(exc)
            paused.set()

    monkeypatch.setattr(deletion, "_sweep", pause)
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_TIME_COST", "1")
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_MEMORY_COST_KIB", "8192")
    suspend(conn, code)
    thread = threading.Thread(target=work, name=f"delete-{code}")
    thread.start()
    assert paused.wait(30) and not failures, failures
    try:
        yield go
    finally:
        go.set()
        thread.join(30)
    assert not thread.is_alive() and not failures, failures


def race(conn, go, racer: Callable[[psycopg.Connection], None]):
    """Start `racer`, give it time to block, let the deletion commit. Returns what it raised."""
    raised: list[BaseException] = []

    def work():
        try:
            with (
                psycopg.connect(connection_url(conn), autocommit=True) as own,
                correlation_context("t"),
            ):
                racer(own)
        except Exception as exc:
            raised.append(exc)

    thread = threading.Thread(target=work)
    thread.start()
    thread.join(1.5)
    go.set()
    thread.join(30)
    assert not thread.is_alive()
    return raised[0] if raised else None


def test_a_job_enqueued_during_deletion_is_refused(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    org = create(conn).org_id

    def enqueue(own):
        with tenant_transaction(own, Scope(org)):
            JobQueue(own, Scope(org)).enqueue("x", {})

    with deleting(conn, monkeypatch) as go:
        raised = race(conn, go, enqueue)
    assert isinstance(raised, ProblemError)
    assert one(conn, "SELECT count(*) FROM job") == 0


def test_an_outbox_row_added_during_deletion_is_refused(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    org = create(conn).org_id

    def add(own):
        with tenant_transaction(own, Scope(org)):
            OutboxStore(own, Scope(org)).add("email", {}, idempotency_key="k")

    with deleting(conn, monkeypatch) as go:
        raised = race(conn, go, add)
    assert isinstance(raised, ProblemError)
    assert one(conn, "SELECT count(*) FROM outbox") == 0


def test_a_reset_requested_during_deletion_leaves_no_token_or_mail(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    create(conn)

    def request(own):
        PasswordResetService(own, settings(conn)).request_reset("admin@example.test", DEVICE)

    with deleting(conn, monkeypatch) as go:
        assert race(conn, go, request) is None  # the neutral response
    assert one(conn, "SELECT count(*) FROM password_reset WHERE used_at IS NULL") == 0
    assert one(conn, "SELECT count(*) FROM outbox") == 0


def test_a_deactivated_identity_gets_no_reset_token(bootstrap_db):
    conn = bootstrap_db
    create(conn)
    conn.execute("UPDATE identity SET status = 'deactivated', deactivated_at = now()")
    with correlation_context("t"):
        PasswordResetService(conn, settings(conn)).request_reset("admin@example.test", DEVICE)
    assert one(conn, "SELECT count(*) FROM password_reset") == 0


def test_an_existing_identity_added_elsewhere_during_deletion_is_refused(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    create(conn)
    identity = one(conn, "SELECT id FROM identity")
    second = create(conn, "SECOND", "other@example.test").org_id

    def add(own):
        add_identity_membership(own, identity, second)

    with deleting(conn, monkeypatch) as go:
        raised = race(conn, go, add)
    assert isinstance(raised, ProblemError)
    memberships = "SELECT count(*) FROM identity_membership WHERE identity_id = %s"
    assert one(conn, memberships, identity) == 0


def test_identity_mail_added_during_deletion_is_refused(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    create(conn)
    identity = one(conn, "SELECT id FROM identity")

    def add(own):
        now = datetime.now(UTC)
        with own.transaction():
            IdentityOutboxStore(own, identity).add_email(
                to="admin@example.test",
                template="t",
                context={},
                idempotency_key="k",
                created_at=now,
                expires_at=now + timedelta(hours=1),
            )

    with deleting(conn, monkeypatch) as go:
        raised = race(conn, go, add)
    assert isinstance(raised, IdentityInactive)
    assert one(conn, "SELECT count(*) FROM outbox") == 0


def test_an_mfa_enrollment_finishing_after_deletion_writes_nothing(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    create(conn)
    identity = one(conn, "SELECT id FROM identity")

    def enroll(own):
        asyncio.run(mfa(own).enroll(identity))

    with deleting(conn, monkeypatch) as go:
        raised = race(conn, go, enroll)
    assert isinstance(raised, ProblemError)
    assert one(conn, "SELECT count(*) FROM mfa_factor") == 0


def test_a_new_identity_accepted_during_deletion_is_rolled_back(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    org = create(conn).org_id

    valid_hash = one(conn, "SELECT password_hash FROM identity")

    def accept(own):
        provider = asyncio.run(build_local_identity_provider(own, settings(conn)))
        with own.transaction():
            identity = provider.create_identity_with_hash("new@example.test", valid_hash)
            add_identity_membership(own, identity, org)

    with deleting(conn, monkeypatch) as go:
        raised = race(conn, go, accept)
    assert isinstance(raised, ProblemError)
    orphans = (
        "SELECT count(*) FROM identity i WHERE status = 'active' AND NOT EXISTS "
        "(SELECT 1 FROM identity_membership m WHERE m.identity_id = i.id)"
    )
    assert one(conn, orphans) == 0


def test_two_tenants_sharing_a_person_deleted_at_once(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    first = create(conn).org_id
    second = create(conn, "SECOND", "other@example.test").org_id
    member_of(conn, first, second)
    suspend(conn, "SECOND")

    def other(own):
        deletion.delete(own, "SECOND", REASON)

    with deleting(conn, monkeypatch) as go:
        assert race(conn, go, other) is None
    assert one(conn, "SELECT count(*) FROM identity_membership") == 0
    assert one(conn, "SELECT count(*) FROM identity WHERE status = 'active'") == 0
    assert one(conn, "SELECT count(*) FROM identity WHERE email = %s", PERSON) == 0


def test_a_queued_job_cannot_be_claimed_once_deletion_reads_the_file_list(
    bootstrap_db, monkeypatch
):
    """E18-S13 P4: a part stored after the list was read would stay in the bucket for good."""
    conn = bootstrap_db
    org = create(conn).org_id
    with correlation_context("t"), tenant_transaction(conn, Scope(org)):
        JobQueue(conn, Scope(org)).enqueue("tenant-export", {})
    claimed = []
    real = deletion._pending_objects

    def claim_then_read(own, org_id):
        with psycopg.connect(connection_url(conn), autocommit=True) as worker:
            with worker.transaction():
                claimed.append(WorkerJobQueue(worker).claim())
        return real(own, org_id)

    monkeypatch.setattr(deletion, "_pending_objects", claim_then_read)
    suspend(conn, "FIRST")
    assert run(conn, monkeypatch, *delete_args()) == 0
    assert claimed == [None]


def test_the_certificate_counts_a_detached_audit_month_at_both_stages(
    bootstrap_db, monkeypatch, capsys
):
    """E30-S13 P2: a month detached from the log is a table of its own, and its rows stay too."""
    conn = bootstrap_db
    first = create(conn).org_id
    create(conn, "SECOND", "other@example.test")
    conn.execute("CREATE TABLE audit_log_2020_01 (LIKE audit_log INCLUDING DEFAULTS)")
    conn.execute(
        "INSERT INTO audit_log_2020_01 SELECT * FROM audit_log WHERE action = 'org.bootstrap'"
    )
    months = one(conn, "SELECT count(*) FROM audit_log_2020_01 WHERE org_id = %s", first)
    assert 0 < months < one(conn, "SELECT count(*) FROM audit_log_2020_01")
    suspend(conn, "FIRST")

    assert run(conn, monkeypatch, *delete_args()) == 0
    certificate = json.loads(capsys.readouterr().out)["certificate"]
    retained = certificate["tables"]["retained"]
    assert certificate["completed_at"] and retained["audit_log_2020_01"] == months
    assert retained["audit_log"] == one(
        conn, "SELECT count(*) FROM audit_log WHERE org_id = %s", first
    )
