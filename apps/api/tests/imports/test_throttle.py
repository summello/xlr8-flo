"""E19-S03: the import group's throttle and a file download's headers, on the real app."""

import asyncio
from uuid import uuid4

from flo.api.health import app
from flo.kernel.throttle import IMPORTS
from tests.imports.test_validation import send, upload
from tests.isolation.test_real_sessions import client, headers, login
from tests.security.test_browser_protections import missing_protections
from tests.security.throttle_support import assert_refused, controlled


def test_upload_commit_and_error_file_share_one_window(probe, monkeypatch):
    conn, org, _, admin, _, _ = probe
    now = controlled(monkeypatch, IMPORTS, 2)

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            batch = await upload(browser, [["a", "1", ""]])
            download = await send(browser, "GET", batch, "errors.csv")
            assert download.status_code == 200
            assert download.headers["content-disposition"].startswith("attachment")
            assert missing_protections(download.headers) == []
            assert_refused(await send(browser, "GET", batch, "errors.csv"))
            assert_refused(await send(browser, "POST", batch, "commit", {"mode": "all"}))
            assert_refused(
                await browser.post(
                    "/api/v1/imports",
                    files={"file": ("x.csv", b"key,value,kind\r\n", "text/csv")},
                    data={"template": "probe"},
                    headers=headers(browser, uuid4().hex),
                )
            )
            assert list(IMPORTS.windows) == [str(admin)]
            now[0] += 60
            await upload(browser, [["b", "1", ""]])

    asyncio.run(scenario())
    assert conn.execute("SELECT count(*) FROM import_batch WHERE org_id=%s", (org,)).fetchone() == (
        2,
    )
