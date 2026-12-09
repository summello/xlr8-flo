"""E17-S06 profile preferences on /me and per-user grid preferences."""

import asyncio
import json
from uuid import uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.identity.test_invitations import invites as invites
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db

GRID = "/api/v1/me/grid-preferences/projects.list"


def _patch(browser, body, version):
    send = headers(browser, str(uuid4()))
    send["If-Match"] = version
    return browser.patch("/api/v1/auth/me", json=body, headers=send)


def test_patch_me_sets_clears_validates_and_audits_only_changed_fields(invites):
    conn, a, _ = invites

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            first = (await browser.get("/api/v1/auth/me")).json()
            assert (first["locale"], first["time_zone"], first["theme"]) == (None, None, "system")
            ok = await _patch(browser, {"locale": "de-DE", "time_zone": "Asia/Kolkata"}, '"1"')
            assert ok.status_code == 200, ok.text
            assert ok.json()["locale"] == "de-DE" and ok.headers["etag"] == '"2"'
            # absent = unchanged: display_name and the zone survive a theme-only PATCH
            dark = await _patch(browser, {"theme": "dark"}, '"2"')
            body = dark.json()
            assert (body["locale"], body["time_zone"], body["theme"]) == (
                "de-DE",
                "Asia/Kolkata",
                "dark",
            )
            for bad in (
                {"locale": "en-gb"},
                {"locale": "x" * 40},
                {"time_zone": "Mars/Olympus"},
                {"time_zone": ""},
                {"time_zone": "local"},
                {"theme": "blue"},
                {"theme": None},
                {"identity_id": str(uuid4()), "theme": "dark"},
                {"user_id": str(uuid4()), "theme": "dark"},
                {},
            ):
                assert (await _patch(browser, bad, '"3"')).status_code == 422, bad
            assert (await _patch(browser, {"theme": "light"}, '"2"')).status_code == 409
            cleared = await _patch(browser, {"locale": None, "time_zone": None}, '"3"')
            assert cleared.status_code == 200, cleared.text
            assert cleared.json()["locale"] is None and cleared.json()["theme"] == "dark"
            named = await _patch(browser, {"display_name": "Alice"}, '"4"')
            assert named.status_code == 200, named.text
            assert named.json()["locale"] is None  # display_name alone leaves the rest alone

    asyncio.run(scenario())
    rows = conn.execute(
        "SELECT action, before, after FROM audit_log WHERE target_type='identity' "
        "AND action LIKE 'identity.%%' ORDER BY occurred_at"
    ).fetchall()
    actions = [r[0] for r in rows]
    assert actions == ["identity.profile.set"] * 3 + ["identity.display_name.set"]
    theme_row = json.dumps(rows[1][2])
    assert "dark" in theme_row and "de-DE" not in theme_row


def _select(browser, org):
    return browser.post(
        "/api/v1/auth/organization",
        json={"org_id": str(org)},
        headers=headers(browser, str(uuid4())),
    )


def _doc_of_bytes(size):
    """A grid document whose serialized UTF-8 form is exactly `size` bytes, padded with é."""

    def build(pad):
        return {"density": "comfortable", "views": [{"id": "1", "name": "n", "pad": pad}]}

    def length(doc):
        return len(json.dumps(doc, ensure_ascii=False).encode())

    room = size - length(build(""))
    return build("é" * (room // 2) + "a" * (room % 2))


def _grid_put(browser, body, key=None):
    return browser.put(GRID, json=body, headers=headers(browser, key or str(uuid4())))


def test_grid_preferences_roundtrip_validation_and_csrf(invites):
    conn, a, b = invites
    other = conn.execute(
        "SELECT identity_id FROM identity_membership WHERE org_id=%s", (b,)
    ).fetchone()[0]
    with tenant_transaction(conn, Scope(a)):
        conn.execute(
            "INSERT INTO user_grid_preference(org_id,user_id,grid_id,preferences) "
            'VALUES (%s,%s,\'projects.list\',\'{"density":"compact","views":[]}\')',
            (a, other),
        )
    me = admin_id(conn)
    conn.execute("INSERT INTO identity_membership(identity_id, org_id) VALUES (%s,%s)", (me, b))

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await _select(browser, a)).status_code == 204
            # another person's row in the same organization is never returned
            seen = await browser.get(GRID)
            assert seen.json() == {
                "grid_id": "projects.list",
                "preferences": {"density": "comfortable", "views": []},
                "stored": False,
            }
            no_csrf = await browser.put(GRID, json={"density": "compact", "views": []})
            assert no_csrf.status_code == 403
            doc = {"density": "compact", "views": [{"id": "v1", "name": "Mine", "x": [1]}]}
            assert (await _grid_put(browser, doc)).status_code == 200
            assert (await _grid_put(browser, doc)).status_code == 200  # twice = one row
            assert (await browser.get(GRID)).json()["preferences"] == doc
            assert (await browser.get(GRID)).json()["stored"] is True
            # explicitly saved defaults are a stored row, distinct from an absent one
            assert (
                await _grid_put(browser, {"density": "comfortable", "views": []})
            ).status_code == 200
            assert (await browser.get(GRID)).json()["stored"] is True
            assert (await _grid_put(browser, doc)).status_code == 200
            assert (await _grid_put(browser, {"density": "huge", "views": []})).status_code == 422
            views = [{"id": str(i), "name": "n"} for i in range(51)]
            assert (await _grid_put(browser, {"views": views})).status_code == 422
            assert (await _grid_put(browser, {"views": [{"name": "n"}]})).status_code == 422
            big = [{"id": "1", "name": "n", "pad": "x" * 70000}]
            assert (await _grid_put(browser, {"views": big})).status_code == 422
            # the limit counts UTF-8 bytes as PostgreSQL stores them, not ASCII-escaped JSON:
            # 20000 two-byte characters (40 KB, but 120 KB escaped) fit; 33000 (66 KB) do not
            fits = [{"id": "1", "name": "n", "pad": "é" * 20000}]
            assert (await _grid_put(browser, {"views": fits})).status_code == 200
            over = [{"id": "1", "name": "n", "pad": "é" * 33000}]
            assert (await _grid_put(browser, {"views": over})).status_code == 422
            # exact boundary: 65536 UTF-8 bytes (the column's octet_length) pass, 65537 do not
            for size, status in ((65536, 200), (65537, 422)):
                assert (await _grid_put(browser, _doc_of_bytes(size))).status_code == status, size
            assert (await _grid_put(browser, doc)).status_code == 200
            assert (await browser.get("/api/v1/me/grid-preferences/Bad%20Id")).status_code == 422
            # the profile follows the person across organizations; grid views do not
            await _patch(browser, {"locale": "fr-FR"}, '"1"')
            switch = await _select(browser, b)
            assert switch.status_code == 204, switch.text
            assert (await browser.get("/api/v1/auth/me")).json()["locale"] == "fr-FR"
            assert (await browser.get(GRID)).json()["preferences"]["views"] == []

    asyncio.run(scenario())
    with tenant_transaction(conn, Scope(a)):
        assert conn.execute(
            "SELECT count(*) FROM user_grid_preference WHERE user_id=%s", (me,)
        ).fetchone() == (1,)
