"""E30-S13 P1: a stored file whose row was never written is deleted a day later."""

import asyncio

import psycopg
import pytest

from flo.api.health import app
from flo.kernel.jobs.runner import TransientJobError
from flo.kernel.migrate import apply_migrations, discover_migrations
from flo.kernel.storage import (
    enqueue_pending_purge,
    opaque_storage_key,
    pending_purge_handler,
    put_pending,
)
from flo.kernel.tenancy.context import Scope
from flo.modules.collaboration import service as collaboration
from flo.modules.ops import tenant_export as te
from tests.authz.conftest import ROOT, load_migration
from tests.collaboration.conftest import collaboration_db as collaboration_db
from tests.collaboration.test_attachments import document, upload
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.ops.test_tenant_export import EXPORT, MemoryStorage, tick
from tests.ops.test_tenant_export import storage as storage
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url
from tests.requisitions.test_header import header_db as header_db


def pending(conn):
    return [str(r[0]) for r in conn.execute("SELECT storage_key FROM pending_object").fetchall()]


def age(conn, hours):
    conn.execute(
        "UPDATE pending_object SET created_at = now() - make_interval(hours => %s)", (hours,)
    )


def test_an_attachment_cut_off_before_its_row_is_purged_a_day_later(collaboration_db, monkeypatch):
    db, store, req, _, _ = collaboration_db
    url = document(req) + "/attachments"

    def killed(*_):
        raise RuntimeError("the process died after the upload")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            with monkeypatch.context() as patch:
                patch.setattr(collaboration, "settle_pending", killed)
                assert (await upload(browser, url)).status_code == 500
            assert len(store.objects) == 1 and pending(db[0]) == list(store.objects)
            again = await upload(browser, url)
            assert again.status_code == 201, again.text

    asyncio.run(scenario())
    [orphan] = pending(db[0])  # the finished upload left no pending row
    assert len(store.objects) == 2
    age(db[0], 23)
    tick(db, store, monkeypatch)
    assert orphan in store.objects and pending(db[0]) == [orphan]
    age(db[0], 25)
    tick(db, store, monkeypatch)
    [kept] = db[0].execute("SELECT storage_key FROM attachment_version").fetchone()
    assert list(store.objects) == [kept] and pending(db[0]) == []


class Mortal(MemoryStorage):
    """Once `dies` is set, the process ends right after an upload arrives: nothing cleans up."""

    dies = dead = False

    def put(self, key, data, *, content_type):
        super().put(key, data, content_type=content_type)
        if self.dies:
            self.dead = True
            raise SystemExit

    def delete(self, key):
        if self.dead:
            raise SystemExit
        super().delete(key)


def test_an_export_part_cut_off_before_its_row_is_rebuilt_and_the_first_copy_purged(
    header_db, monkeypatch
):
    db = header_db
    store = Mortal()

    async def request():
        async with client(app) as browser:
            await login(browser)
            asked = await browser.post(EXPORT, headers=headers(browser, "one"))
            assert asked.status_code == 202, asked.text
            return asked.json()["id"]

    export = asyncio.run(request())
    db[0].execute("DELETE FROM job")  # the parts are built by hand below

    def build():
        with psycopg.connect(connection_url(db[0])) as conn:
            te._run(conn, Scope(db[1]), export, 1, store)

    store.dies = True
    with pytest.raises(SystemExit):
        build()
    store.dies = store.dead = False
    build()
    [part] = db[0].execute("SELECT storage_key FROM tenant_export_part").fetchall()
    [orphan] = pending(db[0])
    assert set(store.objects) == {part[0], orphan}
    age(db[0], 25)
    tick(db, store, monkeypatch)
    assert list(store.objects) == [part[0]] and pending(db[0]) == []


def test_only_the_organization_with_an_abandoned_key_is_purged_and_a_failed_delete_is_kept(
    header_db,
):
    db = header_db
    ours, theirs = Scope(db[1]), Scope(db[2])
    stubborn = opaque_storage_key()
    keys = [stubborn, opaque_storage_key()]

    class Stubborn(MemoryStorage):
        def delete(self, key):
            if key == stubborn:
                raise OSError("the bucket is away")
            super().delete(key)

    store = Stubborn()
    for key in keys:
        put_pending(db[0], ours, store, key, b"x", content_type="text/plain")
    age(db[0], 25)
    fresh = opaque_storage_key()
    put_pending(db[0], theirs, store, fresh, b"x", content_type="text/plain")
    with psycopg.connect(connection_url(db[0])) as conn:
        assert enqueue_pending_purge(conn) == 1
    [(org, payload)] = (
        db[0].execute("SELECT org_id, payload FROM job WHERE kind = 'pending-object-purge'")
    ).fetchall()
    assert (org, payload) == (db[1], {})

    class Job:
        org_id = db[1]

    purge = pending_purge_handler(lambda: psycopg.connect(connection_url(db[0])), lambda: store)
    with pytest.raises(TransientJobError):
        purge(Job())
    assert set(store.objects) == set(pending(db[0])) == {stubborn, fresh}

    # nobody is a member any more, and it is still found
    db[0].execute("DELETE FROM job")
    db[0].execute("DELETE FROM identity_membership WHERE org_id = %s", (db[1],))
    with psycopg.connect(connection_url(db[0])) as conn:
        assert enqueue_pending_purge(conn) == 1


def test_migration_up_down_up_keeps_other_data(empty_database):
    [path] = (ROOT / "migrations").glob("*_operations_leftovers.py")
    story = load_migration(path, "operations_leftovers")
    earlier = [r for r in discover_migrations(MIGRATIONS) if r.revision < story.revision]
    apply_migrations(earlier, empty_database)
    with psycopg.connect(empty_database, autocommit=True) as conn:
        conn.execute(
            "INSERT INTO platform_quota_state (metric, unit, trigger_value, limit_value, "
            "updated_at) VALUES ('r2_storage', 'bytes', 1, 2, now())"
        )
        story.upgrade(conn)
        story.downgrade(conn)
        assert conn.execute(
            "SELECT to_regclass('pending_object'), to_regclass('email_sent_removed')"
        ).fetchone() == (None, None)
        assert conn.execute("SELECT count(*) FROM platform_quota_state").fetchone() == (1,)
        story.upgrade(conn)
        assert conn.execute(
            "SELECT relrowsecurity, relforcerowsecurity FROM pg_class "
            "WHERE oid = 'pending_object'::regclass"
        ).fetchone() == (True, True)
