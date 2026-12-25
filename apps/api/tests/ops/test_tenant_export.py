"""TEN-008, COMP-005, PRIV-005, SEC-010 (E18-S07): the full tenant export on real Postgres."""

import asyncio
import csv
import hashlib
import io
import json
import random
import re
import zipfile
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg
import pyotp
import pytest

from flo.api.health import app
from flo.api.imports import get_import_storage
from flo.kernel.jobs.runner import JobRunner
from flo.kernel.logging import correlation_context
from flo.kernel.migrate import apply_migrations, discover_migrations
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.kernel.throttle import TENANT_EXPORTS
from flo.modules.ops import tenant_export as te
from flo.modules.org import deletion
from tests.authz.conftest import ROOT, load_migration
from tests.identity.test_demo_status import PERSON, member_of
from tests.identity.test_shared_deactivation import grant as grant_role
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import connection_url
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.security.throttle_support import assert_refused, controlled

EXPORT = "/api/v1/organization/export"
MARKER_A, MARKER_B = "MARKER-ALPHA", "MARKER-BRAVO"


class MemoryStorage:
    def __init__(self):
        self.objects = {}

    def put(self, key, data, *, content_type):
        self.objects[key] = data

    def get(self, key):
        return self.objects[key]

    def delete(self, key):
        self.objects.pop(key, None)

    def usage_bytes(self):
        return sum(len(v) for v in self.objects.values())


@pytest.fixture
def storage(header_db):  # noqa: F811
    held = MemoryStorage()
    app.dependency_overrides[get_import_storage] = lambda: held
    return held


def seed(db, storage, org, marker, files=(b"one", b"two", b"three"), display=None):
    """A unit carrying the marker, and one attachment version per payload, stored for real."""
    conn, admin = db[0], db[3]
    conn.execute(
        "INSERT INTO org_unit (org_id, id, code, name, kind) VALUES (%s, %s, %s, %s, 'bu')",
        (org, uuid4(), marker[-5:], marker),
    )
    ids = []
    for position, data in enumerate(files):
        attachment, key = uuid4(), str(uuid4())
        payload = marker.encode() + b"-" + data
        storage.objects[key] = payload
        conn.execute(
            "INSERT INTO attachment (id, org_id, document_type, document_id, created_by) "
            "VALUES (%s, %s, 'requisition', %s, %s)",
            (attachment, org, uuid4(), admin),
        )
        conn.execute(
            "INSERT INTO attachment_version (id, org_id, attachment_id, version, "
            "original_filename, "
            "display_name, storage_key, media_type, size_bytes, sha256, scan_status, uploaded_by) "
            "VALUES (%s, %s, %s, 1, %s, %s, %s, 'text/plain', %s, %s, 'clean', %s)",
            (
                uuid4(),
                org,
                attachment,
                f"{marker}.txt",
                display[position] if display else f"{marker}.txt",
                key,
                len(payload),
                hashlib.sha256(payload).hexdigest(),
                admin,
            ),
        )
        ids.append((attachment, payload))
    return ids


def drain(db, storage):
    """Run the job queue as the cron tick does, until nothing is left to claim."""
    url = connection_url(db[0])

    def connect():
        return psycopg.connect(url)

    for _ in range(12):
        with connect() as conn:
            conn.execute("UPDATE job SET run_after = now() WHERE state = 'queued'")
        with connect() as conn:
            report = JobRunner(
                conn,
                {
                    te.EXPORT_JOB_KIND: te.export_job_handler(connect, lambda: storage),
                    te.PURGE_JOB_KIND: te.purge_job_handler(connect, lambda: storage),
                },
                random_fraction=random.random,
            ).run(25.0)
        if not report.claimed:
            return


def unzip(blob):
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        return {name: archive.read(name) for name in archive.namelist()}


async def run_export(browser, db, storage, key="export"):
    response = await browser.post(EXPORT, headers=headers(browser, key))
    assert response.status_code == 202, response.text
    await asyncio.to_thread(drain, db, storage)
    [export] = [e for e in (await browser.get(EXPORT)).json() if e["id"] == response.json()["id"]]
    return export


async def parts(browser, export):
    got = []
    for part in export["parts"]:
        response = await browser.get(f"{EXPORT}/{export['id']}/parts/{part['n']}")
        assert response.status_code == 200, response.text
        got.append(unzip(response.content))
    return got


def rows(blob):
    return list(csv.DictReader(io.StringIO(blob.decode())))


def test_export_is_complete_scoped_to_the_tenant_and_the_manifest_matches(header_db, storage):  # noqa: F811
    db = header_db
    seed(db, storage, db[1], MARKER_A)
    seed(db, storage, db[2], MARKER_B)

    async def scenario():
        async with client(app) as a:
            await login(a)
            export = await run_export(a, db, storage)
            assert export["status"] == "done", export
            return export, await parts(a, export)

    export, archives = asyncio.run(scenario())
    data = archives[0]
    # Every part's content: nothing of B anywhere, in any file, in any part.
    for archive in archives:
        for name, content in archive.items():
            for other in (MARKER_B, "second@example.test", str(db[2])):
                assert other.encode() not in content, (name, other)
    assert MARKER_A.encode() in data["data/org_unit.csv"]
    # users.csv is membership-scoped; organization.csv is the table-driven file, once.
    assert [r["email"] for r in rows(data["data/users.csv"])] == ["admin@example.test"]
    assert len(rows(data["data/organization.csv"])) == 1
    assert not [n for n in data if n.startswith("data/audit_log_") or "ledger_lineage" in n]
    assert "storage_key" not in rows(data["data/attachment_version.csv"])[0]
    assert "legal_hold_reason" not in rows(data["data/organization_code.csv"])[0]
    assert not {"data/auth_session.csv", "data/job.csv", "data/outbox.csv"} & data.keys()
    # The manifest's counts and digests are those of the files.
    manifest = json.loads(data["manifest.json"])
    assert manifest["export_id"] == export["id"]
    for path, facts in manifest["files"].items():
        assert hashlib.sha256(data[path]).hexdigest() == facts["sha256"], path
        assert len(rows(data[path])) == facts["rows"], path
    files = {n: c for archive in archives[1:] for n, c in archive.items() if n != "manifest.json"}
    assert len(manifest["attachments"]) == len(files) == 3
    for entry in manifest["attachments"]:
        assert hashlib.sha256(files[entry["path"]]).hexdigest() == entry["sha256"]
        assert "key" not in entry
    # Audited: the request and each download, with the part number.
    actions = (
        db[0]
        .execute(
            "SELECT action, after FROM audit_log WHERE org_id = %s "
            "AND action LIKE 'tenant.export_%%' "
            "ORDER BY id",
            (db[1],),
        )
        .fetchall()
    )
    assert [a for a, _ in actions] == ["tenant.export_requested"] + [
        "tenant.export_downloaded"
    ] * len(archives)
    assert [after["part"] for _, after in actions[1:]] == [p["n"] for p in export["parts"]]


def test_attachments_split_into_parts_under_the_cap_and_the_last_part_lists_them_all(
    header_db,  # noqa: F811
    storage,
    monkeypatch,
):
    db = header_db
    seed(db, storage, db[1], MARKER_A, (b"1", b"2", b"3"))
    monkeypatch.setattr(te, "PART_BYTES", 20)  # each payload is 14 bytes: one per part

    async def scenario():
        async with client(app) as a:
            await login(a)
            export = await run_export(a, db, storage)
            return export, await parts(a, export)

    export, archives = asyncio.run(scenario())
    assert export["status"] == "done"
    assert [p["file_name"] for p in export["parts"]] == [
        "data-1.zip",
        "files-1.zip",
        "files-2.zip",
        "files-3.zip",
    ]
    last = json.loads(archives[-1]["manifest.json"])
    by_name = {p["file_name"]: p for p in last["parts"]}
    for part in export["parts"][:-1]:
        assert by_name[part["file_name"]]["sha256"] == part["sha256"]
        assert by_name[part["file_name"]]["bytes"] == part["size_bytes"]
    assert [len(a) - ("manifest.json" in a) for a in archives[1:]] == [1, 1, 1]


# -- what is exported: table-driven, secret-free -------------------------------------------------


def test_a_table_added_later_is_exported_with_no_code_change_and_an_excluded_one_is_not(header_db):  # noqa: F811
    conn = header_db[0]
    conn.execute("CREATE TABLE zz_later (org_id uuid NOT NULL, note text)")
    # A detached audit partition is an ordinary table and gets its own file.
    conn.execute("CREATE TABLE audit_log_2001_01 (org_id uuid NOT NULL, note text)")
    try:
        found = te.export_tables(conn)
    finally:
        conn.execute("DROP TABLE zz_later, audit_log_2001_01")
    assert {"zz_later", "audit_log_2001_01", "audit_log", "organization"} <= found.keys()
    assert not set(te.EXCLUDED) & found.keys()
    # Views and attached partitions are never listed; storage keys are dropped.
    assert "ledger_lineage" not in found
    assert not [
        t for t in found if re.fullmatch(r"audit_log_\d{4}_\d{2}", t) and t != "audit_log_2001_01"
    ]
    assert "storage_key" not in [c for c, _ in found["attachment_version"]]


def test_attached_audit_partition_rows_appear_once_through_the_parent(header_db, storage):  # noqa: F811
    db = header_db
    [partition] = db[0].execute(
        "SELECT c.relname FROM pg_inherits i JOIN pg_class c ON c.oid = i.inhrelid "
        "WHERE i.inhparent = 'audit_log'::regclass AND c.relname ~ '^audit_log_[0-9]{4}_[0-9]{2}$' "
        "ORDER BY c.relname LIMIT 1"
    ).fetchone() or (None,)
    assert partition, "the migrated database has an audit partition"
    total = (
        db[0].execute("SELECT count(*) FROM audit_log WHERE org_id = %s", (db[1],)).fetchone()[0]
    )
    assert total > 0

    async def scenario():
        async with client(app) as a:
            await login(a)
            export = await run_export(a, db, storage)
            return await parts(a, export)

    # The two audit rows the request and the first download write come after the snapshot.
    [data, *_] = asyncio.run(scenario())
    ids = [r["id"] for r in rows(data["data/audit_log.csv"])]
    assert len(ids) == len(set(ids)) >= total
    assert f"data/{partition}.csv" not in data


def test_secret_looking_column_fails_the_gate_and_so_does_a_dropped_exclusion(
    header_db, monkeypatch
):  # noqa: F811
    conn = header_db[0]
    assert te.export_tables(conn)  # the real schema passes
    conn.execute("CREATE TABLE zz_planted (org_id uuid NOT NULL, api_token text)")
    try:
        with pytest.raises(te.UnreviewedSecretColumn, match="zz_planted.api_token"):
            te.export_tables(conn)
    finally:
        conn.execute("DROP TABLE zz_planted")
    # Plant: forget the session table's exclusion and its token hash is caught, not exported.
    monkeypatch.setattr(
        te, "EXCLUDED", {k: v for k, v in te.EXCLUDED.items() if k != "auth_session"}
    )
    with pytest.raises(te.UnreviewedSecretColumn, match="auth_session.token_hash"):
        te.export_tables(conn)


def test_formula_cells_are_defused_unless_the_column_is_numeric():
    assert te._cell("=SUM(A1)", "text") == "'=SUM(A1)"
    assert te._cell("@x", "text") == "'@x"
    assert te._cell("-5.0000", "numeric") == "-5.0000"
    assert te._cell("-5", "text") == "'-5"
    assert te._cell(None, "text") == ""


# -- who, how many, what lifecycle ---------------------------------------------------------------


def test_only_an_mfa_verified_organization_administrator_may_export(header_db, storage):  # noqa: F811
    db = header_db
    member_of(db[0], db[1])

    async def scenario():
        async with client(app) as a, client(app) as person, client(app) as unenrolled:
            await login(a)
            await login(person, PERSON, enroll=False)
            await login(unenrolled, enroll=False)
            export = await run_export(a, db, storage)
            refused = await person.post(EXPORT, headers=headers(person, "p"))
            listed = await person.get(EXPORT)
            part = await person.get(f"{EXPORT}/{export['id']}/parts/1")
            blocked = await unenrolled.post(EXPORT, headers=headers(unenrolled, "u"))
            return refused, listed, part, blocked

    refused, listed, part, blocked = asyncio.run(scenario())
    assert {refused.status_code, listed.status_code, part.status_code} <= {403, 404}
    assert (
        blocked.status_code == 403 and blocked.headers["www-authenticate"] == "mfa"
    )  # enrolled, not verified


def test_a_custom_administrator_without_a_second_step_cannot_export(header_db, storage):  # noqa: F811
    """E18-S14 P2: organization.admin on a custom role does not make the account privileged."""
    db = header_db
    custom_person(db, "organization.admin", "vendor.sensitive.reveal")
    [(person,)] = db[0].execute("SELECT id FROM identity WHERE email = %s", (PERSON,)).fetchall()

    async def scenario():
        async with client(app) as admin, client(app) as custom:
            await login(admin)
            await login(custom, PERSON, enroll=False)
            export = await run_export(admin, db, storage)
            return [
                await custom.post(EXPORT, headers=headers(custom, "x")),
                await custom.get(EXPORT),
                await custom.get(f"{EXPORT}/{export['id']}/parts/1"),
            ]

    refused = asyncio.run(scenario())
    # The sign-in gate does not cover this account, so only the export's own guard refuses it.
    assert db[0].execute(
        "SELECT privileged_role_grants FROM identity WHERE id = %s", (person,)
    ).fetchone() == (0,)
    assert [r.status_code for r in refused] == [403, 403, 403]
    assert {r.headers["www-authenticate"] for r in refused} == {"mfa-enroll"}


def grant(db, role, permission):
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute(
            "INSERT INTO role_permission (org_id, role_id, permission_code) VALUES (%s, %s, %s)",
            (db[1], role, permission),
        )


def custom_person(db, *permissions):
    """PERSON holding one custom role with exactly these permissions."""
    member_of(db[0], db[1])
    [(person,)] = db[0].execute("SELECT id FROM identity WHERE email = %s", (PERSON,)).fetchall()
    role = uuid4()
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute(
            "INSERT INTO role (id, org_id, code, name) VALUES (%s, %s, 'exporter', 'Exporter')",
            (role, db[1]),
        )
        db[0].execute(
            "INSERT INTO user_role (id, org_id, user_id, role_id, scope_type, scope_id) "
            "VALUES (%s, %s, %s, %s, 'org', %s)",
            (uuid4(), db[1], person, role, db[1]),
        )
    for permission in permissions:
        grant(db, role, permission)
    return role


async def login_with_second_step(browser):
    """`login` enrolls only accounts the sign-in gate holds back, and a custom role is not one."""
    await login(browser, PERSON, enroll=False)
    enrolled = await browser.post(
        "/api/v1/auth/mfa/enroll",
        headers=headers(browser, "custom-enroll"),
        json={"password": "disposable bootstrap test passphrase"},
    )
    assert enrolled.status_code == 200, enrolled.text
    confirmed = await browser.post(
        "/api/v1/auth/mfa/confirm",
        headers=headers(browser, "custom-confirm"),
        json={"code": pyotp.TOTP(enrolled.json()["secret"]).now()},
    )
    assert confirmed.status_code == 204, confirmed.text


def open_work(db):
    with tenant_transaction(db[0], Scope(db[1])):
        exports = db[0].execute("SELECT count(*) FROM tenant_export").fetchone()[0]
        jobs = db[0].execute("SELECT count(*) FROM job WHERE kind LIKE '%export%'").fetchone()[0]
    return exports, jobs


def test_the_export_needs_the_vendor_details_permission_at_request_and_at_download(
    header_db,  # noqa: F811
    storage,
):
    """VEN-014 (E30-S18): organization.admin alone does not reach what the vendor page masks."""
    db = header_db
    role = custom_person(db, "organization.admin")

    async def scenario():
        async with client(app) as admin, client(app) as custom:
            await login(admin)
            await login_with_second_step(custom)
            before = open_work(db)
            refused = await custom.post(EXPORT, headers=headers(custom, "same"))
            assert refused.status_code == 403, refused.text  # plant: drop it from the POST
            assert "www-authenticate" not in refused.headers
            assert open_work(db) == before == (0, 0)
            grant(db, role, "vendor.sensitive.reveal")
            allowed = await custom.post(EXPORT, headers=headers(custom, "same"))
            assert allowed.status_code == 202, allowed.text  # the refusal used no key
            await asyncio.to_thread(drain, db, storage)
            [export] = (await custom.get(EXPORT)).json()
            part = f"{EXPORT}/{export['id']}/parts/1"
            assert export["status"] == "done"
            assert (await custom.get(part)).status_code == 200
            # taken away between the request and the download
            with tenant_transaction(db[0], Scope(db[1])):
                db[0].execute(
                    "DELETE FROM role_permission WHERE role_id = %s "
                    "AND permission_code = 'vendor.sensitive.reveal'",
                    (role,),
                )
            assert (await custom.get(part)).status_code == 403  # plant: drop it from the download
            assert (await custom.get(EXPORT)).status_code == 200  # the list holds no vendor data
            assert (await admin.get(part)).status_code == 200

    asyncio.run(scenario())


def test_the_vendor_details_permission_alone_reaches_no_export_route(header_db, storage):  # noqa: F811
    db = header_db
    custom_person(db, "vendor.sensitive.reveal")

    async def scenario():
        async with client(app) as admin, client(app) as custom:
            await login(admin)
            await login_with_second_step(custom)
            export = await run_export(admin, db, storage)
            return [
                await custom.post(EXPORT, headers=headers(custom, "x")),
                await custom.get(EXPORT),
                await custom.get(f"{EXPORT}/{export['id']}/parts/1"),
            ]

    assert [r.status_code for r in asyncio.run(scenario())] == [403, 403, 403]


def test_a_foreign_export_id_is_404_and_a_second_open_request_is_409(header_db, storage):  # noqa: F811
    db = header_db

    async def scenario():
        async with client(app) as a, client(app) as b:
            await login(a)
            await login(b, "second@example.test")
            first = await a.post(EXPORT, headers=headers(a, "one"))
            second = await a.post(EXPORT, headers=headers(a, "two"))
            await asyncio.to_thread(drain, db, storage)
            done = [e for e in (await a.get(EXPORT)).json() if e["status"] == "done"]
            foreign = await b.get(f"{EXPORT}/{done[0]['id']}/parts/1")
            theirs = (await b.get(EXPORT)).json()
            again = await a.post(EXPORT, headers=headers(a, "three"))
            return first, second, foreign, theirs, again

    first, second, foreign, theirs, again = asyncio.run(scenario())
    assert first.status_code == 202 and first.json()["status"] == "queued"
    assert second.status_code == 409 and second.json()["checks"]["problem"] == "export_in_progress"
    assert foreign.status_code == 404 and theirs == []
    assert again.status_code == 202  # nothing is open any more


def test_a_missing_object_fails_the_export_naming_the_attachment_and_leaves_nothing_stored(
    header_db,  # noqa: F811
    storage,
):
    db = header_db
    [(attachment, _)] = seed(db, storage, db[1], MARKER_A, (b"gone",))
    [(key,)] = (
        db[0]
        .execute(
            "SELECT storage_key FROM attachment_version WHERE attachment_id = %s", (attachment,)
        )
        .fetchall()
    )
    del storage.objects[key]

    async def scenario():
        async with client(app) as a:
            await login(a)
            export = await run_export(a, db, storage)
            return export, await a.get(f"{EXPORT}/{export['id']}/parts/1")

    export, download = asyncio.run(scenario())
    assert export["status"] == "failed" and str(attachment) in export["error"]
    assert export["parts"] == [] and download.status_code == 404
    assert storage.objects == {}  # the data part was deleted with the failed export
    assert db[0].execute(
        "SELECT count(*) FROM audit_log WHERE org_id = %s AND action = 'tenant.export_failed'",
        (db[1],),
    ).fetchone() == (1,)
    assert db[0].execute(
        "SELECT count(*) FROM notification WHERE event = 'tenant.export.failed'"
    ).fetchone() == (1,)


def test_a_failed_part_job_that_exhausts_its_attempts_deletes_every_stored_part(header_db, storage):  # noqa: F811
    db = header_db
    seed(db, storage, db[1], MARKER_A, (b"x",))
    before = set(storage.objects)

    class Flaky(MemoryStorage):
        def get(self, key):
            if key in before:
                raise OSError("bucket unreachable")  # a failure the handler may not name safely
            return super().get(key)

    flaky = Flaky()
    flaky.objects = storage.objects

    # _files_zip reports any read failure as a missing file (ponytail): same cleanup either way.
    async def scenario():
        async with client(app) as a:
            await login(a)
            return await run_export(a, db, flaky)

    export = asyncio.run(scenario())
    assert export["status"] == "failed"
    assert set(storage.objects) == before


def tick(db, storage, monkeypatch):
    """One cron tick of the real jobs endpoint code, storage swapped for memory."""
    from flo.api import document_types, internal
    from flo.kernel.config import Settings
    from flo.kernel.outbox.dispatcher import OutboxSummary

    monkeypatch.setattr(document_types, "register_document_types", lambda: None)
    monkeypatch.setattr(internal, "create_email_sender", lambda settings: object())
    monkeypatch.setattr(internal.OutboxDispatcher, "run", lambda self, budget: OutboxSummary())
    monkeypatch.setattr(internal, "create_storage", lambda settings: storage)
    db[0].execute("UPDATE job SET run_after = now() WHERE state = 'queued'")
    return internal._run_jobs_tick(Settings())


def test_purge_after_seven_days_runs_from_the_tick_only_for_the_organization_holding_an_expired_export(  # noqa: E501
    header_db,  # noqa: F811
    storage,
    monkeypatch,
):
    db = header_db

    def purge(export_id):
        db[0].execute(
            "UPDATE tenant_export SET expires_at = now() - interval '1 minute' WHERE id = %s",
            (export_id,),
        )
        tick(db, storage, monkeypatch)  # enqueues the purge and runs it

    async def scenario():
        async with client(app) as a, client(app) as b:
            await login(a)
            await login(b, "second@example.test")
            mine = await run_export(a, db, storage)
            theirs = await run_export(b, db, storage, "b")
            await asyncio.to_thread(purge, mine["id"])
            return mine, theirs, await a.get(f"{EXPORT}/{mine['id']}/parts/1")

    mine, theirs, after = asyncio.run(scenario())
    assert mine["status"] == theirs["status"] == "done"
    statuses = dict(db[0].execute("SELECT id::text, status FROM tenant_export").fetchall())
    assert statuses == {mine["id"]: "expired", theirs["id"]: "done"}
    assert len(storage.objects) == len(theirs["parts"])
    assert db[0].execute(
        "SELECT count(*) FROM tenant_export_part WHERE storage_key IS NULL"
    ).fetchone() == (len(mine["parts"]),)
    assert after.status_code == 404


def test_a_dead_worker_does_not_lock_the_tenant_out_the_tick_fails_the_stuck_export(
    header_db,  # noqa: F811
    storage,
    monkeypatch,
):
    db = header_db

    async def scenario():
        async with client(app) as a:
            await login(a)
            first = await a.post(EXPORT, headers=headers(a, "one"))
            assert first.status_code == 202
            assert (await a.post(EXPORT, headers=headers(a, "two"))).status_code == 409
            # The worker died: the export has made no progress for two hours.
            db[0].execute(
                "UPDATE tenant_export SET status = 'running', "
                "updated_at = now() - interval '2 hours'"
            )
            storage.objects["leftover"] = b"data-part"
            db[0].execute(
                "INSERT INTO tenant_export_part (org_id, export_id, n, file_name, storage_key, "
                "size_bytes, sha256) SELECT org_id, id, 1, 'data-1.zip', 'leftover', 9, 'x' "
                "FROM tenant_export"
            )
            await asyncio.to_thread(tick, db, storage, monkeypatch)
            return first.json()["id"], await a.post(EXPORT, headers=headers(a, "three"))

    export_id, again = asyncio.run(scenario())
    assert db[0].execute(
        "SELECT status, error FROM tenant_export WHERE id = %s", (export_id,)
    ).fetchone() == ("failed", te.STUCK)
    assert "leftover" not in storage.objects
    assert again.status_code == 202


def test_a_failed_export_whose_object_would_not_delete_keeps_its_key_until_purge_deletes_it(
    header_db,  # noqa: F811
    storage,
    monkeypatch,
):
    db = header_db
    [(attachment, _)] = seed(db, storage, db[1], MARKER_A, (b"gone",))
    [(gone,)] = (
        db[0]
        .execute(
            "SELECT storage_key FROM attachment_version WHERE attachment_id = %s", (attachment,)
        )
        .fetchall()
    )
    del storage.objects[gone]
    failing = {"on": True}

    class Stubborn(MemoryStorage):
        def delete(self, key):
            if failing["on"]:
                raise OSError("bucket unreachable")
            super().delete(key)

    held = Stubborn()
    held.objects = storage.objects

    async def scenario():
        async with client(app) as a:
            await login(a)
            return await run_export(a, db, held)

    export = asyncio.run(scenario())
    assert export["status"] == "failed"
    # The data part could not be deleted: its key is kept, the object still exists.
    [(key,)] = (
        db[0]
        .execute("SELECT storage_key FROM tenant_export_part WHERE export_id = %s", (export["id"],))
        .fetchall()
    )
    assert key is not None and key in held.objects
    failing["on"] = False
    tick(db, held, monkeypatch)
    assert db[0].execute(
        "SELECT count(*) FROM tenant_export_part WHERE storage_key IS NOT NULL"
    ).fetchone() == (0,)
    assert key not in held.objects
    assert db[0].execute("SELECT status FROM tenant_export").fetchone() == ("failed",)


def test_an_attachment_display_name_cannot_escape_its_archive_directory(header_db, storage):  # noqa: F811
    db = header_db
    names = ["../../escape.txt", "..\\..\\win.txt", "a/b/c.txt", "..", "", "bell\x07ctl\x1f.txt"]
    seed(db, storage, db[1], MARKER_A, tuple(str(i).encode() for i in names), names)

    async def scenario():
        async with client(app) as a:
            await login(a)
            export = await run_export(a, db, storage)
            return export, await parts(a, export)

    export, blobs = asyncio.run(scenario())
    assert export["status"] == "done"
    members = [n for blob in blobs for n in blob if n.startswith("attachments/")]
    assert len(members) == len(names) == len(set(members))
    for member in members:
        pieces = member.split("/")
        assert len(pieces) == 3 and pieces[0] == "attachments" and pieces[2] not in ("", "..", ".")
        assert "\\" not in member and not re.search(r"[\x00-\x1f]", member)
    manifest = json.loads(blobs[-1]["manifest.json"])
    listed = {f["path"] for f in manifest["attachments"]} if "attachments" in manifest else set()
    assert not listed or listed == set(members)


def test_every_excluded_table_really_has_an_org_id_column(header_db):  # noqa: F811
    held = {
        name
        for (name,) in header_db[0]
        .execute(
            "SELECT table_name FROM information_schema.columns "
            "WHERE table_schema = 'public' AND column_name = 'org_id'"
        )
        .fetchall()
    }
    assert set(te.EXCLUDED) <= held


def test_throttle_refuses_the_eleventh_request_and_its_idempotency_key_stays_usable(
    header_db,  # noqa: F811
    storage,
    monkeypatch,
):
    db = header_db
    controlled(monkeypatch, TENANT_EXPORTS, 1)

    async def scenario():
        async with client(app) as a:
            await login(a)
            first = await a.post(EXPORT, headers=headers(a, "one"))
            refused = await a.post(EXPORT, headers=headers(a, "two"))
            await asyncio.to_thread(drain, db, storage)
            TENANT_EXPORTS.windows.clear()
            retried = await a.post(EXPORT, headers=headers(a, "two"))
            return first, refused, retried

    first, refused, retried = asyncio.run(scenario())
    assert first.status_code == 202
    assert_refused(refused)
    assert retried.status_code == 202, retried.text  # the refused POST claimed no key


def test_the_limit_is_ten_a_minute_per_identity():
    assert (TENANT_EXPORTS.limit, TENANT_EXPORTS.seconds) == (10, 60)


# -- suspension (E18-S06 P3) --------------------------------------------------------------------


def test_suspended_within_grace_can_request_and_download_and_after_grace_cannot(header_db, storage):  # noqa: F811
    db = header_db
    clock = {"now": datetime.now(UTC)}
    app.state.suspension_clock = lambda: clock["now"]

    async def scenario():
        async with client(app) as a:
            await login(a)
            db[0].execute(
                "UPDATE organization_code SET suspended_at = now(), suspension_grace_days = 30 "
                "WHERE org_id = %s",
                (db[1],),
            )
            export = await run_export(a, db, storage)
            within = await a.get(f"{EXPORT}/{export['id']}/parts/1")
            clock["now"] = datetime.now(UTC) + timedelta(days=31)
            ended_post = await a.post(EXPORT, headers=headers(a, "late"))
            ended_get = await a.get(f"{EXPORT}/{export['id']}/parts/1")
            return export, within, ended_post, ended_get

    try:
        export, within, ended_post, ended_get = asyncio.run(scenario())
    finally:
        del app.state.suspension_clock
    assert export["status"] == "done" and within.status_code == 200
    for refused in (ended_post, ended_get):
        assert refused.status_code == 403
        assert refused.json()["checks"]["problem"] == "organization_access_ended"


# -- the migration -------------------------------------------------------------------------------


def test_migration_up_down_up_keeps_other_data_and_enforces_one_open_export(empty_database):  # noqa: F811
    story = load_migration(
        ROOT / "migrations/20261217_0146_tenant_export.py", "tenant_export_story"
    )
    earlier = [r for r in discover_migrations(MIGRATIONS) if r.revision < story.revision]
    apply_migrations(earlier, empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as conn,
        correlation_context("te-migration"),
    ):
        from tests.org.test_bootstrap import admin_id, create

        tenant = create(conn)
        actor = admin_id(conn)
        story.upgrade(conn)
        story.downgrade(conn)
        story.upgrade(conn)
        before = conn.execute("SELECT count(*) FROM organization").fetchone()
        story.downgrade(conn)
        story.upgrade(conn)
        assert conn.execute("SELECT count(*) FROM organization").fetchone() == before  # data kept
        scope = Scope(tenant.org_id)
        from flo.kernel.tenancy.rls import tenant_transaction

        def insert(status):
            with tenant_transaction(conn, scope):
                conn.execute(
                    "INSERT INTO tenant_export (org_id, id, requester_id, status) "
                    "VALUES (%s, %s, %s, %s)",
                    (tenant.org_id, uuid4(), actor, status),
                )

        insert("done")
        insert("failed")
        insert("queued")
        with pytest.raises(psycopg.errors.UniqueViolation):
            insert("running")
        with pytest.raises(psycopg.errors.CheckViolation):
            insert("cancelled")  # there is no cancel


def test_files_that_are_not_scan_cleared_are_listed_in_the_manifest_but_never_zipped(
    header_db,  # noqa: F811
    storage,
):
    db = header_db
    seeded = seed(db, storage, db[1], MARKER_A, (b"quarantined", b"pending", b"clean", b"basic"))
    for (attachment, _), status in zip(
        seeded, ("quarantined", "pending", "clean", "basic_checks_passed"), strict=True
    ):
        db[0].execute(
            "UPDATE attachment_version SET scan_status = %s WHERE attachment_id = %s",
            (status, attachment),
        )

    async def scenario():
        async with client(app) as a:
            await login(a)
            export = await run_export(a, db, storage)
            return export, await parts(a, export)

    export, blobs = asyncio.run(scenario())
    assert export["status"] == "done"
    zipped = {n: v for blob in blobs for n, v in blob.items() if n.startswith("attachments/")}
    assert sorted(zipped.values()) == sorted(seeded[i][1] for i in (2, 3))
    listed = {e["attachment_id"]: e for e in json.loads(blobs[-1]["manifest.json"])["attachments"]}
    assert set(listed) == {str(a) for a, _ in seeded}
    for (attachment, _), withheld in zip(seeded, (True, True, False, False), strict=True):
        entry = listed[str(attachment)]
        assert ("withheld" in entry) is withheld and ("path" in entry) is not withheld
        assert ("part" in entry) is not withheld


def test_sealed_bid_content_is_left_out_until_the_deadline_and_the_manifest_says_so(
    lifecycle_db,  # noqa: F811
):
    from flo.api.collaboration import get_collaboration_storage
    from tests.imports.test_upload import MemoryStorage as UploadStorage
    from tests.sourcing.test_sealed import FIGURES, back_date, seeded

    db, _ = lifecycle_db
    held = UploadStorage()
    app.dependency_overrides[get_collaboration_storage] = lambda: held

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            return await seeded(db, browser)

    try:
        rfq, done = asyncio.run(scenario())
    finally:
        app.dependency_overrides.pop(get_collaboration_storage, None)
    scope = Scope(db[1])
    # A note and its revision on a sealed bid, with the audit row that carries the text.
    from flo.kernel.audit import ActorKind, AuditActor, audit_event

    marker = "NOTE-FIGURE-98765.4321"
    note, who = uuid4(), db[0].execute("SELECT id FROM identity LIMIT 1").fetchone()[0]
    db[0].execute(
        "INSERT INTO note (id, org_id, document_type, document_id, author_id, body, visibility) "
        "VALUES (%s, %s, 'bid', %s, %s, %s, 'internal')",
        (note, db[1], done[0][0].id, who, marker),
    )
    db[0].execute(
        "INSERT INTO note_revision (org_id, note_id, body, visibility, edited_by) "
        "VALUES (%s, %s, %s, 'internal', %s)",
        (db[1], note, marker, who),
    )
    audit_event(
        db[0],
        scope,
        actor=AuditActor(ActorKind.USER, who),
        action="note.create",
        target_type="note",
        target_id=note,
        after={"body": marker},
    )

    # A replacement's mandatory reason is free text audited against the RFQ.
    from datetime import UTC, datetime

    from flo.kernel.logging import correlation_context as _ctx
    from flo.modules.sourcing.schemas import BidReplace
    from tests.sourcing.test_bids import bids as bid_service

    reason = "REASON-FIGURE-98765.4321"
    with _ctx("replace"):
        bid_service(db).replace(
            rfq.id, done[0][0].id, BidReplace(reason=reason, sent_at=datetime.now(UTC))
        )

    def snapshot():
        data, manifest, plan = te._snapshot(db[0], scope, uuid4())
        csvs = unzip(data)
        return csvs, manifest, plan

    csvs, manifest, plan = snapshot()
    for table in ("bid", "bid_line", "bid_requirement"):
        assert manifest["files"][f"data/{table}.csv"]["rows"] == 0, table
    assert not any(f.encode() in blob for blob in csvs.values() for f in FIGURES[:1])
    assert not any(marker.encode() in blob for blob in csvs.values())  # note, revision, audit
    assert not any(reason.encode() in blob for blob in csvs.values())  # a replacement's reason
    assert manifest["files"]["data/note.csv"]["rows"] == 0
    assert manifest["files"]["data/attachment_version.csv"]["rows"] == 0  # evidence names too
    assert manifest["files"]["data/audit_log.csv"]["rows"] > 0  # the audit row stays, redacted
    assert (
        manifest["sealed_bids"]["omitted_bids"] == 3 and plan == []
    )  # two bids and the replacement draft
    sealed = [e for e in manifest["attachments"] if e.get("withheld") == "sealed bid"]
    assert len(sealed) == len(done) and not any("path" in e for e in sealed)

    back_date(db, rfq)
    csvs, manifest, plan = snapshot()
    assert manifest["files"]["data/bid.csv"]["rows"] == 3
    assert manifest["files"]["data/bid_line.csv"]["rows"] > 0
    assert manifest["sealed_bids"]["omitted_bids"] == 0
    assert manifest["files"]["data/note.csv"]["rows"] == 1
    assert manifest["files"]["data/note_revision.csv"]["rows"] == 1
    assert (
        marker.encode() in csvs["data/note.csv"] and marker.encode() in csvs["data/audit_log.csv"]
    )
    assert reason.encode() in csvs["data/audit_log.csv"]
    assert len([e for part in plan for e in part]) == len(done)


def test_migration_bookkeeping_tables_are_not_exported(header_db):  # noqa: F811
    conn = header_db[0]
    conn.execute("CREATE TABLE migration_9999_note (org_id uuid NOT NULL, note text)")
    try:
        found = te.export_tables(conn)
    finally:
        conn.execute("DROP TABLE migration_9999_note")
    assert not [t for t in found if t.startswith("migration_")]


def test_progress_between_selection_and_failure_keeps_a_stuck_candidate_alive(
    header_db,  # noqa: F811
    storage,
    monkeypatch,
):
    db = header_db

    async def scenario():
        async with client(app) as a:
            await login(a)
            return (await a.post(EXPORT, headers=headers(a, "one"))).json()["id"]

    export_id = asyncio.run(scenario())
    db[0].execute("UPDATE tenant_export SET updated_at = now() - interval '2 hours'")
    real = te._fail

    def worker_progresses_first(conn, scope, id, message, storage, **kwargs):
        conn.execute("UPDATE tenant_export SET updated_at = now()")  # a part just landed
        real(conn, scope, id, message, storage, **kwargs)

    monkeypatch.setattr(te, "_fail", worker_progresses_first)
    with psycopg.connect(connection_url(db[0])) as conn:
        te.fail_stuck(conn, lambda: storage)
    assert db[0].execute(
        "SELECT status FROM tenant_export WHERE id = %s", (export_id,)
    ).fetchone() == ("queued",)


def test_a_put_that_reaches_the_bucket_and_then_raises_leaves_no_stored_object(
    header_db,  # noqa: F811
    storage,
):
    db = header_db
    seed(db, storage, db[1], MARKER_A, (b"x",))
    before = set(storage.objects)

    class TimesOut(MemoryStorage):
        def put(self, key, data, *, content_type):
            super().put(key, data, content_type=content_type)
            raise TimeoutError("read timed out after the bytes were sent")

    held = TimesOut()
    held.objects = storage.objects

    async def scenario():
        async with client(app) as a:
            await login(a)
            return await run_export(a, db, held)

    export = asyncio.run(scenario())
    assert export["status"] == "failed"
    assert set(storage.objects) == before  # every attempt's object was deleted


def test_a_part_streams_in_one_mebibyte_slices_not_one_chunk_per_newline():
    from flo.api.tenant_export import CHUNK, slices

    data = b"\n" * (2 * CHUNK + 5)  # a newline-heavy zip would be 2 MiB of one-byte lines
    chunks = list(slices(data))
    assert [len(c) for c in chunks] == [CHUNK, CHUNK, 5] and b"".join(chunks) == data


def test_a_detached_audit_partition_is_redacted_like_audit_log():
    for table in ("audit_log", "audit_log_2026_08"):
        columns, condition = te._redaction(table)
        assert columns == {"before", "after"} and f"{table}.target_type" in condition
    assert te._redaction("note")[0] == frozenset()


def test_one_object_that_will_not_delete_does_not_stop_the_other_exports_being_purged(
    header_db,  # noqa: F811
    storage,
):
    from types import SimpleNamespace

    from flo.kernel.jobs.runner import TransientJobError

    db = header_db
    for n in (1, 2):
        export = uuid4()
        db[0].execute(
            "INSERT INTO tenant_export (org_id, id, requester_id, status, expires_at) "
            "VALUES (%s, %s, %s, 'done', now() - interval '1 minute')",
            (db[1], export, db[3]),
        )
        storage.objects[f"k{n}"] = b"x"
        db[0].execute(
            "INSERT INTO tenant_export_part (org_id, export_id, n, file_name, storage_key, "
            "size_bytes, sha256) VALUES (%s, %s, 1, 'data-1.zip', %s, 1, 'x')",
            (db[1], export, f"k{n}"),
        )

    class Stubborn(MemoryStorage):
        def delete(self, key):
            if key == "k1":
                raise OSError("unreachable")
            super().delete(key)

    held = Stubborn()
    held.objects = storage.objects
    url = connection_url(db[0])
    handler = te.purge_job_handler(lambda: psycopg.connect(url), lambda: held)
    with pytest.raises(TransientJobError):
        handler(SimpleNamespace(org_id=db[1]))  # the handler reads only org_id
    assert "k2" not in storage.objects and "k1" in storage.objects
    assert sorted(s for (s,) in db[0].execute("SELECT status FROM tenant_export").fetchall()) == [
        "done",
        "expired",
    ]


def test_a_legal_holds_reason_is_in_no_file_of_the_export(header_db, storage):  # noqa: F811
    """E18-S13 P3: the audit row stays, the operator's note does not."""
    db = header_db
    reason = "SECRET-MATTER-42"
    deletion.hold(db[0], "FIRST", reason)

    async def scenario():
        async with client(app) as a:
            await login(a)
            export = await run_export(a, db, storage)
            assert export["status"] == "done", export
            return await parts(a, export)

    archives = asyncio.run(scenario())
    assert not [n for z in archives for n, blob in z.items() if reason.encode() in blob]
    [held] = [
        r for r in rows(archives[0]["data/audit_log.csv"]) if r["action"] == "org.legal_hold_set"
    ]
    assert held["reason"] == held["before"] == held["after"] == ""


def test_a_late_purge_does_not_extend_the_download(header_db, storage):  # noqa: F811
    db = header_db

    async def scenario():
        async with client(app) as a:
            await login(a)
            export = await run_export(a, db, storage)
            db[0].execute("UPDATE tenant_export SET expires_at = now() - interval '1 second'")
            part = await a.get(f"{EXPORT}/{export['id']}/parts/1")
            [listed] = (await a.get(EXPORT)).json()
            return part, listed

    part, listed = asyncio.run(scenario())
    assert part.status_code == 404 and storage.objects  # still stored, no longer served
    assert listed["status"] == "expired" and listed["parts"] == []


def test_a_removed_person_is_named_as_this_organization_last_knew_them(header_db, storage):  # noqa: F811
    """E30-S13 P13: their profile now belongs to them and to their other organizations."""
    db = header_db
    member_of(db[0], db[1], db[2])
    person = db[0].execute("SELECT id FROM identity WHERE email = %s", (PERSON,)).fetchone()[0]
    grant_role(db, db[1], person, "requestor")

    async def scenario():
        async with client(app) as a:
            await login(a)
            gone = await a.post(
                f"/api/v1/admin/users/{person}/deactivate", headers=headers(a, "remove")
            )
            assert gone.status_code == 204, gone.text
            db[0].execute(
                "UPDATE identity SET email = 'later@elsewhere.example', display_name = 'Later' "
                "WHERE id = %s",
                (person,),
            )
            first = await parts(a, await run_export(a, db, storage))
            # The month is detached, then archived out of the database.
            db[0].execute("CREATE TABLE audit_log_2020_01 (LIKE audit_log INCLUDING DEFAULTS)")
            db[0].execute(
                "INSERT INTO audit_log_2020_01 SELECT * FROM audit_log "
                "WHERE action = 'identity.deactivate'"
            )
            db[0].execute("ALTER TABLE audit_log DISABLE TRIGGER USER")
            db[0].execute("DELETE FROM audit_log WHERE action = 'identity.deactivate'")
            detached = await parts(a, await run_export(a, db, storage, "two"))
            db[0].execute("DROP TABLE audit_log_2020_01")
            db[0].execute(
                "INSERT INTO invitation (id, org_id, email, role_code, scope_type, invited_by, "
                "sent_at, expires_at, used_at, used_by) "
                "VALUES (%s, %s, 'old@x.example', 'r', 'org', %s, now(), now(), now(), %s)",
                (uuid4(), db[1], db[3], person),
            )
            archived = await parts(a, await run_export(a, db, storage, "three"))
            return first, detached, archived

    row = {"id": str(person), "email": PERSON, "display_name": "", "status": "removed"}
    first, detached, archived = asyncio.run(scenario())
    for data, email in ((first, PERSON), (detached, PERSON), (archived, "")):
        users = rows(data[0]["data/users.csv"])
        assert [u for u in users if u["id"] == str(person)] == [row | {"email": email}]
        assert len(users) == 2
        assert b"elsewhere.example" not in b"".join(data[0].values())
