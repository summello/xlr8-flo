"""E19-S04: hash reputation lookup, quarantine, retry job and the one download gate."""

import asyncio
import http.client
import logging
import re
import urllib.error
from collections import Counter
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from flo.api.collaboration import get_hash_lookup
from flo.api.health import app
from flo.kernel.adapters.malwarebazaar import MalwareBazaarLookup, create_hash_lookup
from flo.kernel.config import Settings
from flo.kernel.jobs.queue import Job, JobState
from flo.kernel.jobs.runner import TransientJobError
from flo.modules.collaboration import jobs
from tests.collaboration.test_attachments import audits, document, upload
from tests.isolation.test_real_sessions import client, login
from tests.org.test_bootstrap import connection_url

KEY = "K" * 24
SHA = "ab" * 32


class Fake:
    def __init__(self, *answers):
        self.answers, self.seen = list(answers), []

    def lookup(self, sha256):
        self.seen.append(sha256)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]


@pytest.mark.parametrize(
    "status,body,answer",
    [
        (200, b'{"query_status":"ok","data":[{}]}', "known_malware"),
        (200, b'{"query_status":"hash_not_found"}', "unknown"),
        (200, b'{"query_status":"illegal_hash"}', "unavailable"),
        (200, b"<html>", "unavailable"),
        (200, b"[]", "unavailable"),
        (429, b'{"query_status":"hash_not_found"}', "unavailable"),
        (503, b"", "unavailable"),
    ],
)
def test_adapter_answers_and_sends_only_the_hash(status, body, answer):
    sent = []

    def requester(url, request_headers, data, timeout):
        sent.append((url, dict(request_headers), data, timeout))
        return status, body

    assert MalwareBazaarLookup(KEY, requester=requester).lookup(SHA) == answer
    assert sent == [
        (
            "https://mb-api.abuse.ch/api/v1/",
            {"Auth-Key": KEY, "Content-Type": "application/x-www-form-urlencoded"},
            f"query=get_info&hash={SHA}".encode(),
            5.0,
        )
    ]


@pytest.mark.parametrize(
    "error",
    [
        TimeoutError(),
        urllib.error.URLError("down"),
        OSError(),
        http.client.IncompleteRead(b"x"),
        http.client.BadStatusLine("garbage"),
    ],
)
def test_adapter_error_is_unavailable_never_unknown(error):
    """Plant: treating a provider error as not known must fail here and in the upload test."""

    def requester(*_):
        raise error

    assert MalwareBazaarLookup(KEY, requester=requester).lookup(SHA) == "unavailable"


def test_no_key_means_no_lookup():
    assert create_hash_lookup(Settings.model_construct(malware_hash_api_key=None)) is None


def lookup_with(fake):
    app.dependency_overrides[get_hash_lookup] = lambda: fake


def version(db):
    return db[0].execute("SELECT id,scan_status,sha256 FROM attachment_version").fetchone()


def run_job(db, lookup, *, attempts=1):
    """Run the queued job the way the runner does, on its own connection."""
    row = db[0].execute("SELECT payload,max_attempts FROM job WHERE kind=%s", (jobs.JOB_KIND,))
    payload, maximum = row.fetchone()
    job = Job(
        uuid4(), db[1], jobs.JOB_KIND, payload, JobState.RUNNING, attempts, maximum,
        None, None, None, "t", None,
    )  # fmt: skip
    handler = jobs.job_handler(lambda: psycopg.connect(connection_url(db[0])), lambda: lookup)
    handler(job)


def test_known_malware_is_refused_and_nothing_is_stored(collaboration_db):
    db, store, req, _, _ = collaboration_db
    fake = Fake("known_malware")
    lookup_with(fake)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            response = await upload(browser, document(req) + "/attachments")
            assert response.status_code == 422, response.text
            assert (
                response.json()["detail"] == "This file matches known malware and was not stored."
            )
            assert not store.objects
            assert db[0].execute("SELECT count(*) FROM attachment").fetchone() == (0,)
            assert audits(db, "attachment.refused") == 1

    asyncio.run(scenario())
    assert fake.seen == [sha256(b"%PDF-1.7").hexdigest()]


def test_unknown_is_downloadable_not_clean(collaboration_db):
    db, _, req, _, _ = collaboration_db
    lookup_with(Fake("unknown"))

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            row = (await upload(browser, document(req) + "/attachments")).json()
            assert row["scan_status"] == "basic_checks_passed"
            got = await browser.get("/api/v1/attachments/" + row["id"] + "/content")
            assert got.status_code == 200
            assert db[0].execute("SELECT count(*) FROM job").fetchone() == (0,)

    asyncio.run(scenario())


def pending_upload(db, req):
    async def scenario():
        async with client(app) as browser:
            await login(browser)
            row = (await upload(browser, document(req) + "/attachments")).json()
            assert row["scan_status"] == "pending"
            got = await browser.get("/api/v1/attachments/" + row["id"] + "/content")
            assert got.status_code == 409
            assert got.json()["checks"]["problem"] == "file_unavailable"

    asyncio.run(scenario())
    assert db[0].execute("SELECT payload FROM job WHERE kind=%s", (jobs.JOB_KIND,)).fetchall() == [
        ({"version_id": str(version(db)[0])},)
    ]


def notices(db):
    return (
        db[0]
        .execute(
            "SELECT recipient_id,link,reference FROM notification "
            "WHERE event='attachment.quarantined'"
        )
        .fetchall()
    )


def test_timeout_is_pending_then_the_job_passes_it_once(collaboration_db):
    db, _, req, _, _ = collaboration_db
    lookup_with(Fake("unavailable"))
    pending_upload(db, req)
    sha = version(db)[2]
    seen = Fake("unknown")
    run_job(db, seen)
    assert seen.seen == [sha] and version(db)[1] == "basic_checks_passed"
    assert audits(db, "attachment.scan_passed") == 1 and notices(db) == []
    run_job(db, Fake("known_malware"))  # a re-run after it resolved changes nothing
    assert version(db)[1] == "basic_checks_passed" and audits(db, "attachment.quarantined") == 0


def test_job_quarantines_and_tells_only_the_uploader_once(collaboration_db):
    db, _, req, _, _ = collaboration_db
    lookup_with(Fake("unavailable"))
    pending_upload(db, req)
    run_job(db, Fake("known_malware"))
    run_job(db, Fake("unknown"))
    assert version(db)[1] == "quarantined" and audits(db, "attachment.quarantined") == 1
    (uploader,) = db[0].execute("SELECT uploaded_by FROM attachment_version").fetchone()
    assert [n[0] for n in notices(db)] == [uploader]
    assert "file.pdf" not in str(notices(db))


def test_unanswered_retries_then_logs_stuck_once_after_the_last_attempt(collaboration_db, caplog):
    db, _, req, _, _ = collaboration_db
    lookup_with(Fake("unavailable"))
    pending_upload(db, req)
    for attempt in (1, 4):
        with pytest.raises(TransientJobError):
            run_job(db, Fake("unavailable"), attempts=attempt)
    with caplog.at_level(logging.ERROR):
        run_job(db, Fake("unavailable"), attempts=5)
    assert version(db)[1] == "pending"
    stuck = [r for r in caplog.records if "business_monitor=attachment_scan_stuck" in r.message]
    assert len(stuck) == 1 and "attachment-scanning.md" in stuck[0].message


READ_CALL = re.compile(r"\b(?:storage|self\.storage|store)\.get\(|presign_get\(")
# every reader of object bytes in src, with the number of call sites in each
READERS = {
    "modules/collaboration/service.py": 1,  # content: the one attachment read, gated below
    "modules/reporting/background.py": 1,  # generated export file, not an attachment
    "modules/imports/service.py": 1,  # import source file, not an attachment
    "modules/imports/validation.py": 1,  # import source file, not an attachment
    "modules/imports/jobs.py": 1,  # import source file, not an attachment
    # The finished export's own part, and the attachment zip: only READABLE_SCANS versions are
    # planned into it (test_tenant_export.py covers quarantined and pending).
    "modules/ops/tenant_export.py": 2,
}


def test_every_object_read_path_is_known_and_attachment_reads_are_gated():
    """Plant: a new `storage.get` outside this list, or a skipped status check, fails here."""
    src = Path(__file__).parents[2] / "src" / "flo"
    found = Counter()
    for p in src.rglob("*.py"):
        if "kernel" not in p.parts and (n := len(READ_CALL.findall(p.read_text()))):
            found[str(p.relative_to(src))] = n
    assert found == READERS


@pytest.mark.parametrize("state", ["pending", "quarantined", "rejected"])
def test_quarantined_and_pending_files_are_unavailable_on_every_read_path(collaboration_db, state):
    db, _, req, _, _ = collaboration_db
    lookup_with(Fake("unknown"))

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            row = (await upload(browser, document(req) + "/attachments")).json()
            second = await upload(
                browser, "/api/v1/attachments/" + row["id"] + "/versions", data=b"%PDF-2"
            )
            assert second.status_code == 201
            db[0].execute("UPDATE attachment_version SET scan_status=%s", (state,))
            for query in ("", "?version=1", "?version=2"):
                got = await browser.get("/api/v1/attachments/" + row["id"] + "/content" + query)
                assert got.status_code == 409, got.text
            assert audits(db, "attachment.download") == 0

    asyncio.run(scenario())


def test_vendor_upload_holds_no_vendor_row_lock_during_the_lookup(collaboration_db, monkeypatch):
    """P3: no document row is locked while the provider is awaited, even in a keyed POST."""
    from flo.api.health import app as _app  # noqa: F401
    from tests.vendors.test_vendors import body, send

    db, _, _, _, _ = collaboration_db
    locks = []

    class Probe:
        def lookup(self, sha256):
            with psycopg.connect(connection_url(db[0]), autocommit=True) as other:
                for mode in ("FOR UPDATE", "FOR NO KEY UPDATE"):
                    try:
                        other.execute(f"SELECT id FROM vendor WHERE id=%s {mode} NOWAIT", (vendor,))
                        locks.append("free")
                    except psycopg.errors.LockNotAvailable:
                        locks.append("held")
            return "unknown"

    lookup_with(Probe())
    vendor = None

    async def scenario():
        nonlocal vendor
        async with client(app) as browser:
            await login(browser)
            vendor = (await send(browser, "POST", data=body())).json()["id"]
            response = await upload(browser, f"/api/v1/documents/vendor/{vendor}/attachments")
            assert response.status_code == 201, response.text

    asyncio.run(scenario())
    assert locks == ["free", "free"]
