"""E30-S05: import source files count toward the storage limit (TEN-004, OPS-004)."""

import asyncio
from hashlib import sha256

from flo.api.health import app
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.modules.imports.multipart import Upload
from flo.modules.imports.service import ImportService
from tests.imports.test_upload import MemoryStorage
from tests.imports.test_validation import send
from tests.imports.test_validation import upload as upload_over_http
from tests.isolation.test_real_sessions import client, login
from tests.org.test_plans import admin, one, override, race, refused, store_file

DATA = b"key,value\n" + b"a,b\n" * 10  # 50 bytes
SIZE = len(DATA)
BATCHES = "SELECT count(*) FROM import_batch WHERE org_id=%s"


def import_file(conn, org, storage, key=None):
    upload = Upload("probe", "data.csv", "text/csv", DATA, sha256(DATA).hexdigest())
    with correlation_context("plan-test"):
        service = ImportService(conn, Scope(org), admin(conn, org), storage)
        return service.upload(upload, key)


def test_import_fills_the_quota_exactly_and_one_byte_more_is_refused(probe):
    conn, org, _, _, _, _ = probe
    storage = MemoryStorage()
    override(conn, "storage", 2 * SIZE - 1)
    import_file(conn, org, storage)
    error = refused(lambda: import_file(conn, org, storage), "storage")
    assert error.checks["used"] == str(SIZE)
    assert len(storage.objects) == 1
    assert one(conn, BATCHES, (org,)) == 1
    override(conn, "storage", 2 * SIZE)
    import_file(conn, org, storage)
    assert refused(lambda: store_file(conn, org, 6), "storage").checks["used"] == str(2 * SIZE)


def test_attachments_use_the_space_an_import_needs(probe):
    conn, org, other, _, _, _ = probe
    storage = MemoryStorage()
    override(conn, "storage", 100)
    store_file(conn, org, 100 - SIZE + 1)
    refused(lambda: import_file(conn, org, storage), "storage")
    assert storage.objects == {}
    assert one(conn, "SELECT count(*) FROM pending_object", ()) == 0  # it would block withdrawal
    override(conn, "storage", SIZE, "SECOND")
    import_file(conn, other, storage)  # the first tenant's usage does not count here


def test_keyed_replay_is_free_over_the_limit(probe):
    conn, org, _, _, _, _ = probe
    storage = MemoryStorage()
    first = import_file(conn, org, storage, "once")
    override(conn, "storage", 1)
    assert import_file(conn, org, storage, "once").id == first.id
    refused(lambda: import_file(conn, org, storage, "other"), "storage")
    assert len(storage.objects) == 1


def test_an_uploaded_batch_validates_and_commits_over_the_limit(probe):
    conn = probe[0]

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            id = await upload_over_http(browser, [["a", "ok", ""]])
            override(conn, "storage", 1)
            assert (await send(browser, "POST", id, "validate")).status_code == 200
            result = await send(browser, "POST", id, "commit", {"mode": "atomic"})
            assert result.status_code == 200, result.text
            assert result.json()["result"]["committed"] == 1

    asyncio.run(scenario())


def test_two_imports_at_the_last_bytes(probe):
    conn, org, _, _, _, _ = probe
    override(conn, "storage", SIZE)
    storage = MemoryStorage()
    race(conn, org, lambda c, n: import_file(c, org, storage))  # asserts the loser is refused
    assert one(conn, BATCHES, (org,)) == 1
    assert len(storage.objects) == 1
    assert one(conn, "SELECT count(*) FROM pending_object", ()) == 0


def test_space_taken_between_the_two_checks_leaves_nothing_behind(probe):
    conn, org, _, _, _, _ = probe
    override(conn, "storage", SIZE)

    class Racing(MemoryStorage):
        def put(self, key, data, *, content_type):
            super().put(key, data, content_type=content_type)
            override(conn, "storage", SIZE - 1)  # as if another upload had finished here

    storage = Racing()
    refused(lambda: import_file(conn, org, storage), "storage")
    assert storage.objects == {}
    assert one(conn, "SELECT count(*) FROM pending_object", ()) == 0
