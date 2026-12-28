"""E30-S14: connect, refresh and disconnect an AI assistant, through the production stack."""

import asyncio
import importlib.util
import logging
import re
import threading
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import psycopg
import pyotp
import pytest

from flo.api.health import app
from flo.kernel.identity.local import build_local_identity_provider
from flo.kernel.logging import correlation_context
from flo.kernel.session import assistants
from flo.kernel.session.store import SessionStore, delete_assistant_connections
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.kernel.throttle import ASSISTANT_CONSENT, ASSISTANT_TOKEN
from flo.modules.identity.service import IdentityAuthorizationService
from flo.modules.ops import tenant_export
from flo.modules.ops.retention_map import unclassified
from flo.modules.org import deletion, provisioning
from tests.identity.assistant_client import (
    CHALLENGE,
    CLIENT_ID,
    REDIRECT,
    STATE,
    VERIFIER,
    answer,
    assistant_world,
    code_for,
    code_form,
    connect,
    consent,
    query,
    refresh_form,
    revoke,
    token,
    use,
)
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, connection_url, create, settings
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.security.throttle_support import controlled

ROOT = Path(__file__).resolve().parents[4]
PASSWORD = "disposable bootstrap test passphrase"
ADMIN = "admin@example.test"
MEMBER = "member@example.test"
SWITCH = "/api/v1/organization/ai-assistants"
OWN = "/api/v1/auth/assistants"


def member(conn, org, email=MEMBER):
    provider = asyncio.run(build_local_identity_provider(conn, settings(conn)))
    identity = asyncio.run(provider.create_identity(email, PASSWORD))
    join(conn, identity, org)
    return identity


def join(conn, identity, org):
    conn.execute(
        "INSERT INTO identity_membership(identity_id, org_id) VALUES (%s,%s)",
        (identity, org.org_id),
    )


def switch(conn, org, on=True):
    conn.execute(
        "UPDATE organization_code SET ai_assistants = %s WHERE org_id = %s", (on, org.org_id)
    )


def store(conn):
    return SessionStore(conn, idle_timeout=timedelta(hours=1), absolute_timeout=timedelta(hours=2))


def count(conn, sql, *params):
    return conn.execute(sql, params).fetchone()[0]


def connections(conn):
    return count(conn, "SELECT count(*) FROM assistant_connection")


@pytest.fixture
def world(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    org = create(conn)
    person = member(conn, org)
    switch(conn, org)
    with assistant_world(conn, monkeypatch) as clients:
        yield conn, org, person, clients


def run(scenario):
    asyncio.run(scenario())


@contextmanager
def sixteen_minutes_later():
    app.state.recent_auth_clock = lambda: datetime.now(UTC) + timedelta(minutes=16)
    try:
        yield
    finally:
        del app.state.recent_auth_clock


async def signed_in(browser, email=MEMBER, enroll=False):
    await login(browser, email, enroll=enroll)


def test_connect_refresh_use_and_disconnect(world, caplog):
    conn, org, person, _ = world
    caplog.set_level(logging.DEBUG)

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            preview = await browser.post(
                "/api/v1/oauth/request", json={"query": query()}, headers=headers(browser)
            )
            assert preview.status_code == 200, preview.text
            assert preview.headers["cache-control"] == "no-store"
            body = preview.json()
            assert body["client_name"] == "Desk Assistant"
            assert body["client_host"] == "assistant.example"
            assert body["redirect_host"] == "127.0.0.1:33418" and body["loopback"] is True
            assert body["organization_name"] == "First tenant"
            assert body["organization_id"] == str(org.org_id)
            assert answer(body["cancel_to"]) == {
                "error": "access_denied",
                "state": STATE,
                "iss": "https://xlr8flo.summello.com",
            }
            assert connections(conn) == 0

            granted = await consent(browser)
            assert granted.headers["cache-control"] == "no-store"
            back = answer(granted.json()["redirect_to"])
            assert back["state"] == STATE and back["iss"] == "https://xlr8flo.summello.com"
            assert (await browser.get(OWN)).json()["connections"] == []  # not connected yet

            first = await token(**code_form(back["code"]))
            assert first.status_code == 200, first.text
            assert first.headers["cache-control"] == "no-store"
            tokens = first.json()
            assert tokens["token_type"] == "Bearer" and tokens["expires_in"] == 3600
            assert tokens["scope"] == "read"
            used = await use(tokens["access_token"])
            assert used.json() == {
                "org_id": str(org.org_id),
                "identity_id": str(person),
                "cookie_session": False,
            }
            row = (await browser.get(OWN)).json()
            assert row["enabled"] is True and row["can_manage"] is False
            assert [c["client_name"] for c in row["connections"]] == ["Desk Assistant"]
            assert row["connections"][0]["last_used_at"] is not None

            renewed = await token(**refresh_form(tokens["refresh_token"]))
            assert renewed.status_code == 200, renewed.text
            new = renewed.json()
            assert new["refresh_token"] != tokens["refresh_token"]
            assert (await use(new["access_token"])).status_code == 200

            assert (await revoke("nothing-of-ours")).status_code == 200
            assert (await revoke(new["access_token"], "https://other.example/c")).status_code == 200
            assert connections(conn) == 1
            assert (await revoke(new["access_token"])).status_code == 200
            assert connections(conn) == 0
            assert (await use(new["access_token"])).status_code == 401

            second = await connect(browser)  # by refresh token this time
            assert (await revoke(second["refresh_token"])).status_code == 200
            refused = await use(second["access_token"])
            assert refused.status_code == 401
            assert refused.headers["www-authenticate"] == (
                'Bearer resource_metadata="https://xlr8flo.summello.com/.well-known/'
                'oauth-protected-resource/api/v1/mcp", scope="read"'
            )
            return [back["code"], tokens["access_token"], tokens["refresh_token"]]

    secrets = asyncio.run(scenario()) + [VERIFIER, CHALLENGE, STATE]

    actions = [
        r[0]
        for r in conn.execute(
            "SELECT action FROM audit_log WHERE action LIKE 'assistant.%' ORDER BY occurred_at"
        )
    ]
    assert actions == ["assistant.connected", "assistant.disconnected"] * 2
    mail = conn.execute(
        "SELECT payload, expires_at - created_at FROM outbox "
        "WHERE identity_id = %s AND payload->>'template' = 'assistant-connected-v1'",
        (person,),
    ).fetchall()
    assert len(mail) == 2 and mail[0][1] == timedelta(days=7)
    assert set(mail[0][0]["context"]) == {"client_name", "client_host", "sign_in_url"}

    kept = [
        str(r)
        for table in ("audit_log", "idempotency_key", "outbox")
        for r in conn.execute(f"SELECT * FROM {table}")  # noqa: S608 - fixed table names
    ]
    stored = {r[0] for r in conn.execute("SELECT token_hash FROM assistant_token")}
    # No server runs here to write an access log; the client logs the same request addresses.
    for path in ("request", "consent", "token", "revoke"):
        assert re.search(rf"HTTP Request: POST \S+/api/v1/oauth/{path} ", caplog.text), path
    for secret in secrets:
        assert secret not in caplog.text
        assert secret not in "".join(kept)
        assert secret not in stored


def test_the_export_lists_connections_without_tokens(world):
    conn, org, _, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            return await connect(browser)

    tokens = asyncio.run(scenario())
    tables = tenant_export.export_tables(conn)
    assert "assistant_connection" in tables and "assistant_token" not in tables
    data, _, _ = tenant_export._snapshot(conn, Scope(org.org_id), uuid4())
    for value in (tokens["access_token"], tokens["refresh_token"]):
        assert value.encode() not in data
    assert unclassified(conn) == []


def test_discovery_documents(world):
    async def scenario():
        async with client(app) as anonymous:
            server = (await anonymous.get("/.well-known/oauth-authorization-server")).json()
            resource = (
                await anonymous.get("/.well-known/oauth-protected-resource/api/v1/mcp")
            ).json()
        assert server["issuer"] == "https://xlr8flo.summello.com"
        assert server["code_challenge_methods_supported"] == ["S256"]
        assert server["scopes_supported"] == ["read"]
        assert server["token_endpoint_auth_methods_supported"] == ["none"]
        assert server["authorization_response_iss_parameter_supported"] is True
        assert server["client_id_metadata_document_supported"] is True
        assert resource["resource"] == "https://xlr8flo.summello.com/api/v1/mcp"
        assert resource["authorization_servers"] == [server["issuer"]]

    run(scenario)


FAULTS = [
    ({"response_type": "token"}, "unsupported_response_type"),
    ({"code_challenge": None}, "invalid_request"),
    ({"code_challenge": "short"}, "invalid_request"),
    ({"code_challenge_method": "plain"}, "invalid_request"),
    ({"code_challenge_method": None}, "invalid_request"),
    ({"scope": "write"}, "invalid_scope"),
    ({"scope": "read write"}, "invalid_scope"),
    ({"scope": ""}, "invalid_scope"),
    ({"resource": None}, "invalid_target"),
    ({"resource": "https://elsewhere.example/api/v1/mcp"}, "invalid_target"),
]


def test_a_faulty_request_is_refused(world, monkeypatch):
    conn = world[0]
    monkeypatch.setattr(ASSISTANT_CONSENT, "limit", 1000)

    async def ask(browser, text, path="/api/v1/oauth/request"):
        if path.endswith("consent"):
            response = await consent(browser, text)
        else:
            response = await browser.post(path, json={"query": text}, headers=headers(browser))
        assert response.status_code == 400, response.text
        assert response.headers["cache-control"] == "no-store"
        return response.json()["checks"]

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            for changed, error in FAULTS:
                for path in ("/api/v1/oauth/request", "/api/v1/oauth/consent"):
                    checks = await ask(browser, query(**changed), path)
                    assert checks["problem"] == error, (changed, checks)
                    back = answer(checks["redirect_to"])
                    assert back["error"] == error and back["state"] == STATE
                    assert back["iss"] and checks["redirect_to"].startswith(REDIRECT)
            checks = await ask(browser, query() + "&state=again")
            assert checks["problem"] == "invalid_request"
            # Nothing to go to when the client or the redirect address is not verified.
            for changed in (
                {"client_id": None},
                {"client_id": "https://unknown.example/c"},
            ):
                assert await ask(browser, query(**changed)) == {"problem": "client_not_verified"}
            assert await ask(browser, query() + "&client_id=x") == {
                "problem": "client_not_verified"
            }
            for uri in (
                None,
                "https://evil.example/callback",
                "http://127.0.0.1:33418/other",
                "http://localhost:33418/callback",
                "http://127.0.0.1.evil.example/callback",
                "http://user@127.0.0.1:1/callback",
                REDIRECT + "#x",
            ):
                assert await ask(browser, query(redirect_uri=uri)) == {
                    "problem": "redirect_not_allowed"
                }, uri
            assert connections(conn) == 0
            # A loopback address may have another port.
            moved = await browser.post(
                "/api/v1/oauth/request",
                json={"query": query(redirect_uri="http://127.0.0.1:51000/callback", scope=None)},
                headers=headers(browser),
            )
            assert moved.status_code == 200, moved.text

    run(scenario)


def test_the_redirect_address_keeps_its_own_query():
    request = assistants.AuthorizationRequest(
        CLIENT_ID, "x", "x", "https://a.example/cb?flag&x=%FF&y=a%20b", CHALLENGE, "s 1"
    )
    assert request.answer(code="c") == (
        "https://a.example/cb?flag&x=%FF&y=a%20b&code=c&state=s+1"
        "&iss=https%3A%2F%2Fxlr8flo.summello.com"
    )


def test_consent_is_only_for_the_organization_the_page_named(world):
    """Another tab can switch organization between the page naming one and Connect."""
    conn, org, person, clients = world
    second = create(conn, "SECOND", "second@example.test")
    switch(conn, second)
    join(conn, person, second)

    async def choose(browser, chosen, key):
        response = await browser.post(
            "/api/v1/auth/organization",
            json={"org_id": str(chosen.org_id)},
            headers=headers(browser, key),
        )
        assert response.status_code == 204, response.text

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            await choose(browser, org, "first")
            named = await browser.post(
                "/api/v1/oauth/request", json={"query": query()}, headers=headers(browser)
            )
            assert named.json()["organization_name"] == "First tenant"
            await choose(browser, second, "second")
            clients.fetched.clear()
            refused = await consent(browser, organization=named.json()["organization_id"])
            assert refused.status_code == 409, refused.text
            assert refused.json()["checks"] == {"problem": "organization_changed"}
            assert connections(conn) == 0 and clients.fetched == []
            missing = await browser.post(
                "/api/v1/oauth/consent", json={"query": query()}, headers=headers(browser)
            )
            assert missing.status_code == 422
            # Naming the current one binds the session's organization, as before.
            assert (await consent(browser)).status_code == 200
            assert count(conn, "SELECT org_id FROM assistant_connection") == second.org_id

    run(scenario)


def test_the_clients_name_is_stripped_and_cut(world):
    _, _, _, clients = world
    from flo.kernel.ports.client_metadata import ClientDocument

    clients.documents[CLIENT_ID] = ClientDocument(
        "<b>\u202eEvil\x00\n</b>" + "n" * 300, (REDIRECT,)
    )

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            body = (
                await browser.post(
                    "/api/v1/oauth/request", json={"query": query()}, headers=headers(browser)
                )
            ).json()
            assert body["client_name"] == ("<b>Evil</b>" + "n" * 300)[:80]
            clients.documents[CLIENT_ID] = ClientDocument("\u202e\x00 ", (REDIRECT,))
            empty = await consent(browser)
            assert empty.json()["checks"] == {"problem": "client_not_verified"}

    run(scenario)


def test_token_route_errors_are_oauth_json(world):
    conn, _, _, _ = world

    async def expect(error, **form):
        response = await token(**form)
        assert response.status_code == 400, response.text
        assert response.headers["content-type"] == "application/json"
        assert response.headers["cache-control"] == "no-store"
        assert response.json()["error"] == error, (form, response.json())
        return response.json()

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            code = await code_for(browser)
            await expect("invalid_request", client_id=CLIENT_ID)
            await expect("invalid_request", **code_form(code, code_verifier=""))
            await expect("unsupported_grant_type", grant_type="password", client_id=CLIENT_ID)
            await expect("invalid_target", **code_form(code, resource="https://x.example"))
            await expect("invalid_scope", **code_form(code, scope="write"))
            dead = [
                await expect("invalid_grant", **code_form("unknown")),
                await expect("invalid_grant", **code_form(code, client_id="https://o.example/c")),
                await expect("invalid_grant", **code_form(code, redirect_uri=REDIRECT + "x")),
                await expect("invalid_grant", **code_form(code, code_verifier="w" * 43)),
                await expect("invalid_grant", **refresh_form("unknown")),
            ]
            conn.execute("UPDATE assistant_token SET expires_at = now() - interval '1 second'")
            dead.append(await expect("invalid_grant", **code_form(code)))
            assert len({str(d) for d in dead}) == 1  # never tells which check failed
            async with client(app) as anonymous:
                repeated = await anonymous.post(
                    "/api/v1/oauth/token",
                    content=b"grant_type=authorization_code&grant_type=refresh_token&client_id=x",
                )
            assert repeated.json() == {"error": "invalid_request"}
            for call in (await token(**refresh_form("a\0b")), await revoke("x", "\0")):
                assert (call.status_code, call.json()) == (400, {"error": "invalid_request"})

    run(scenario)


def test_a_code_and_a_token_expire_and_reuse_ends_the_connection(world):
    conn, _, _, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            await code_for(browser)
            lived = count(
                conn, "SELECT expires_at - created_at FROM assistant_token WHERE kind = 'code'"
            )
            assert lived == timedelta(seconds=60)
            conn.execute("DELETE FROM assistant_connection")

            code = await code_for(browser)
            tokens = (await token(**code_form(code))).json()
            assert (await token(**code_form(code))).json()["error"] == "invalid_grant"
            assert connections(conn) == 0
            assert (await use(tokens["access_token"])).status_code == 401

            tokens = await connect(browser)
            new = (await token(**refresh_form(tokens["refresh_token"]))).json()
            again = await token(**refresh_form(tokens["refresh_token"]))
            assert again.json()["error"] == "invalid_grant"
            assert connections(conn) == 0
            assert (await use(new["access_token"])).status_code == 401

            tokens = await connect(browser)
            conn.execute("UPDATE assistant_token SET expires_at = now() - interval '1 second'")
            assert (await use(tokens["access_token"])).status_code == 401
            idle = await token(**refresh_form(tokens["refresh_token"]))
            assert idle.json()["error"] == "invalid_grant"
            assert (await browser.get(OWN)).json()["connections"] == []
            # The next exchange also deletes it: nothing listed, nothing left in the export.
            live = await connect(browser)
            assert connections(conn) == 1
            assert (await use(live["access_token"])).status_code == 200

            # The exchange clears rows nobody can use any more.
            conn.execute("UPDATE assistant_connection SET connected_at = NULL")
            conn.execute("UPDATE assistant_connection SET created_at = now() - interval '2 hours'")
            await connect(browser)
            assert connections(conn) == 1

    run(scenario)


@pytest.mark.parametrize("kind", ["code", "refresh"])
def test_two_concurrent_uses_one_wins_and_the_connection_ends(world, kind):
    conn, _, _, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            code = await code_for(browser)
            if kind == "code":
                return code
            return (await token(**code_form(code))).json()["refresh_token"]

    value = asyncio.run(scenario())
    barrier = threading.Barrier(2)
    results = []

    def redeem():
        with (
            correlation_context("race"),
            psycopg.connect(connection_url(conn), autocommit=True) as other,
        ):
            barrier.wait()
            try:
                if kind == "code":
                    assistants.exchange_code(other, value, CLIENT_ID, REDIRECT, VERIFIER)
                else:
                    assistants.refresh(other, value, CLIENT_ID)
                results.append("issued")
            except assistants.TokenError as error:
                results.append(error.error)

    # Hold the connection row so both are inside their transaction before either decides.
    with psycopg.connect(connection_url(conn)) as holder:
        holder.execute("SELECT 1 FROM assistant_connection FOR UPDATE")
        threads = [threading.Thread(target=redeem) for _ in range(2)]
        for thread in threads:
            thread.start()
        threading.Event().wait(0.5)
        holder.commit()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(results) == ["invalid_grant", "issued"]
    assert connections(conn) == 0


def test_the_product_switch_off_removes_every_route_and_stops_tokens(world, monkeypatch):
    conn, _, _, _ = world

    async def scenario():
        async with client(app) as browser:
            await login(browser, ADMIN)
            tokens = await connect(browser)
            assert (await use(tokens["access_token"])).status_code == 200
            monkeypatch.setenv("FLO_AI_ASSISTANTS_ENABLED", "false")
            body = {"query": query()}
            anywhere = uuid4()
            for method, path, extra in (
                ("GET", "/.well-known/oauth-authorization-server", {}),
                ("GET", "/.well-known/oauth-protected-resource/api/v1/mcp", {}),
                ("POST", "/api/v1/oauth/request", {"json": body}),
                ("POST", "/api/v1/oauth/consent", {"json": body}),
                ("POST", "/api/v1/oauth/token", {"data": code_form("x")}),
                ("POST", "/api/v1/oauth/revoke", {"data": {"token": "x", "client_id": "y"}}),
                ("GET", OWN, {}),
                ("DELETE", f"{OWN}/{anywhere}", {}),
                ("GET", SWITCH, {}),
                ("PUT", SWITCH, {"json": {"enabled": True}}),
                ("DELETE", f"{SWITCH}/{anywhere}", {}),
            ):
                response = await browser.request(method, path, headers=headers(browser), **extra)
                assert response.status_code == 404, (method, path, response.text)
            assert (await use(tokens["access_token"])).status_code == 404
            assert connections(conn) == 1  # kept, merely unreachable

    run(scenario)


def test_the_organization_switch(world):
    conn, org, _, _ = world
    switch(conn, org, False)

    async def put(browser, enabled, key):
        return await browser.put(SWITCH, json={"enabled": enabled}, headers=headers(browser, key))

    async def scenario():
        async with client(app) as person, client(app) as admin:
            await signed_in(person)
            await login(admin, ADMIN)
            named = {"query": query(), "expected_organization_id": str(org.org_id)}
            for path, body in (("request", {"query": query()}), ("consent", named)):
                refused = await person.post(
                    f"/api/v1/oauth/{path}", json=body, headers=headers(person)
                )
                assert refused.status_code == 403
                assert refused.json()["checks"] == {"problem": "assistants_off"}
            assert (await person.get(OWN)).json() == {
                "enabled": False,
                "can_manage": False,
                "connections": [],
            }
            assert (await admin.get(SWITCH)).json() == {"enabled": False, "connections": []}
            assert (await admin.get(OWN)).json()["can_manage"] is True
            # Not an administrator: neither way, and not the general settings route either.
            assert (await put(person, True, "a")).status_code == 403
            assert (await person.get(SWITCH)).status_code == 403
            general = await admin.put(
                "/api/v1/org/settings/ai_assistants",
                json={"value": True},
                headers=headers(admin, "general"),
            )
            assert general.status_code >= 400, general.text
            assert not assistants.is_switched_on(conn, org.org_id)

            with sixteen_minutes_later():
                old = await put(admin, True, "b")
            assert old.status_code == 403 and old.headers["www-authenticate"] == "step-up"
            assert not assistants.is_switched_on(conn, org.org_id)
            assert (await put(admin, True, "c")).json() == {"enabled": True}

            tokens = await connect(person)
            listed = (await admin.get(SWITCH)).json()["connections"]
            assert [(c["person"], c["client_host"]) for c in listed] == [
                (MEMBER, "assistant.example")
            ]
            assert (await put(admin, False, "d")).status_code == 200
            assert connections(conn) == 0
            assert (await use(tokens["access_token"])).status_code == 401
            assert (await token(**refresh_form(tokens["refresh_token"]))).status_code == 400
            assert (await put(admin, True, "e")).status_code == 200
            assert (await use(tokens["access_token"])).status_code == 401

    run(scenario)
    assert (
        count(
            conn,
            "SELECT count(*) FROM audit_log WHERE action = 'organization.ai_assistants_changed'",
        )
        == 3
    )


def test_consent_needs_a_recent_sign_in_and_declining_does_not(world):
    conn, _, _, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            with sixteen_minutes_later():
                preview = await browser.post(
                    "/api/v1/oauth/request", json={"query": query()}, headers=headers(browser)
                )
                assert preview.status_code == 200 and preview.json()["cancel_to"]
                old = await consent(browser)
            assert old.status_code == 403 and old.headers["www-authenticate"] == "step-up"
            assert connections(conn) == 0

    run(scenario)


def test_disconnect_your_own_and_an_administrators(world):
    conn, org, _, _ = world
    member(conn, org, "other@example.test")
    foreign = create(conn, "SECOND", "second@example.test")
    switch(conn, foreign)

    async def scenario():
        async with client(app) as person, client(app) as other, client(app) as admin:
            await signed_in(person)
            await signed_in(other, "other@example.test")
            await login(admin, ADMIN)
            await connect(person)
            tokens = await connect(person)  # two computers are two connections
            mine = (await person.get(OWN)).json()["connections"]
            assert len(mine) == 2
            target = mine[0]["id"]
            refused = await other.delete(f"{OWN}/{target}", headers=headers(other))
            assert refused.status_code == 404
            assert (await other.get(OWN)).json()["connections"] == []
            async with client(app) as stranger:
                await login(stranger, "second@example.test")
                for path in (f"{OWN}/{target}", f"{SWITCH}/{target}"):
                    response = await stranger.delete(path, headers=headers(stranger))
                    assert response.status_code == 404, (path, response.text)
                assert (await stranger.get(SWITCH)).json()["connections"] == []
            assert connections(conn) == 2
            done = await person.delete(f"{OWN}/{target}", headers=headers(person))
            assert done.status_code == 204
            left = (await admin.get(SWITCH)).json()["connections"]
            assert len(left) == 1
            gone = await admin.delete(f"{SWITCH}/{left[0]['id']}", headers=headers(admin))
            assert gone.status_code == 204
            assert (await use(tokens["access_token"])).status_code == 401
            # Disconnecting works in a suspended organization too; connecting does not.
            await connect(person)
            mine = (await person.get(OWN)).json()["connections"]
            conn.execute(
                "UPDATE organization_code SET suspended_at = now() WHERE org_id = %s",
                (org.org_id,),
            )
            for path in ("/api/v1/oauth/request", "/api/v1/oauth/consent"):
                stopped = await person.post(path, json={"query": query()}, headers=headers(person))
                assert stopped.status_code == 403
                assert stopped.json()["checks"] == {"problem": "organization_suspended"}
            done = await person.delete(f"{OWN}/{mine[0]['id']}", headers=headers(person))
            assert done.status_code == 204, done.text

    run(scenario)


def deactivate(conn, org, identity):
    service = IdentityAuthorizationService.for_system(conn, Scope(org.org_id), "test")
    with correlation_context("test"):
        service.deactivate_user(identity, by_membership=True)


def test_access_ends_with_the_person(world):
    conn, org, person, _ = world
    second = create(conn, "SECOND", "second@example.test")
    switch(conn, second)

    async def tokens_for(email=MEMBER, org_id=None):
        async with client(app) as browser:
            await signed_in(browser, email)
            if org_id is not None:
                chosen = await browser.post(
                    "/api/v1/auth/organization",
                    json={"org_id": str(org_id)},
                    headers=headers(browser, "choose"),
                )
                assert chosen.status_code == 204, chosen.text
            return await connect(browser)

    async def status(tokens):
        return (await use(tokens["access_token"])).status_code

    async def scenario():
        # Read-only grace still reads; access ended does not.
        tokens = await tokens_for()
        stamp = "UPDATE organization_code SET suspended_at = %s WHERE org_id = %s"
        conn.execute(stamp, (datetime.now(UTC), org.org_id))
        assert await status(tokens) == 200
        conn.execute(stamp, (datetime.now(UTC) - timedelta(days=400), org.org_id))
        assert await status(tokens) == 401
        conn.execute(stamp, (None, org.org_id))
        assert await status(tokens) == 200

        # Each use reads the person again, so a status change that deleted nothing still ends it.
        state = "UPDATE identity SET status = %s, deactivated_at = %s WHERE id = %s"
        conn.execute(state, ("deactivated", datetime.now(UTC), person))
        assert await status(tokens) == 401
        conn.execute(state, ("active", None, person))
        assert await status(tokens) == 200

        # So do the membership and the organization's switch, changed here without the clean-up that
        # normally deletes the connection too. The refresh token reads the same conditions.
        async def refused():
            assert await status(tokens) == 401
            renewed = await token(**refresh_form(tokens["refresh_token"]))
            assert (renewed.status_code, renewed.json()["error"]) == (400, "invalid_grant")

        conn.execute(
            "CREATE TEMP TABLE kept AS SELECT * FROM identity_membership WHERE identity_id = %s",
            (person,),
        )
        conn.execute("DELETE FROM identity_membership WHERE identity_id = %s", (person,))
        await refused()
        conn.execute("INSERT INTO identity_membership SELECT * FROM kept")
        assert await status(tokens) == 200
        flag = "UPDATE organization_code SET ai_assistants = %s WHERE org_id = %s"
        conn.execute(flag, (False, org.org_id))
        await refused()
        conn.execute(flag, (True, org.org_id))
        assert await status(tokens) == 200

        # A token of one organization never reads another.
        join(conn, person, second)
        there = await tokens_for(org_id=second.org_id)
        assert (await use(tokens["access_token"])).json()["org_id"] == str(org.org_id)
        assert (await use(there["access_token"])).json()["org_id"] == str(second.org_id)

        # Leaving one organization ends that organization's connections only.
        deactivate(conn, org, person)
        assert await status(tokens) == 401
        assert await status(there) == 200
        assert connections(conn) == 1
        # Deactivating the whole identity ends the rest.
        deactivate(conn, second, person)
        assert await status(there) == 401
        assert connections(conn) == 0

    run(scenario)


def test_an_exchange_and_a_deactivation_do_not_deadlock(world, monkeypatch):
    """Both need the person and the connection; each takes the person first."""
    conn, org, person, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            return await code_for(browser)

    code = asyncio.run(scenario())
    held, go = threading.Event(), threading.Event()
    connected = assistants._connected

    def paused(*args):
        held.set()
        assert go.wait(timeout=30)
        connected(*args)

    monkeypatch.setattr(assistants, "_connected", paused)
    results = {}

    def attempt(name, action):
        try:
            with (
                correlation_context("race"),
                psycopg.connect(connection_url(conn), autocommit=True) as other,
            ):
                action(other)
            results[name] = "done"
        except Exception as error:  # noqa: BLE001 - the test names whatever went wrong
            results[name] = repr(error)

    def exchange(other):
        assistants.exchange_code(other, code, CLIENT_ID, REDIRECT, VERIFIER)

    first = threading.Thread(target=attempt, args=("exchange", exchange))
    second = threading.Thread(
        target=attempt, args=("deactivation", lambda other: deactivate(other, org, person))
    )
    first.start()
    assert held.wait(timeout=30)
    second.start()
    second.join(timeout=0.5)  # long enough to reach the lock the exchange holds
    assert second.is_alive()
    go.set()
    for thread in (first, second):
        thread.join(timeout=30)
    assert results == {"exchange": "done", "deactivation": "done"}
    assert connections(conn) == 0


def test_a_password_reset_and_switching_mfa_off_delete_connections(world):
    conn, org, person, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            await connect(browser)
            with correlation_context("assistants-test"):
                store(conn).revoke_all(person)  # what a completed password reset calls
            assert connections(conn) == 0

        async with client(app) as browser:
            await signed_in(browser)
            await browser.get("/api/v1/auth/csrf")
            enrolment = await browser.post(
                "/api/v1/auth/mfa/enroll",
                json={"password": PASSWORD},
                headers=headers(browser, "enrol"),
            )
            secret = enrolment.json()["secret"]
            confirmed = await browser.post(
                "/api/v1/auth/mfa/confirm",
                json={"code": pyotp.TOTP(secret).now()},
                headers=headers(browser, "confirm"),
            )
            assert confirmed.status_code == 204, confirmed.text
            await connect(browser)
            disabled = await browser.request(
                "DELETE",
                "/api/v1/auth/mfa",
                json={"recovery": enrolment.json()["recovery_codes"][0]},
                headers=headers(browser, "off"),
            )
            assert disabled.status_code in (200, 204), disabled.text
            assert connections(conn) == 0

    run(scenario)


def test_every_connection_that_ends_with_something_else_is_audited(world):
    """Password reset and its siblings, ending other sessions, the switch and the 30-day sweep."""
    conn, org, person, _ = world
    second = create(conn, "SECOND", "second@example.test")
    join(conn, person, second)

    def connected(*orgs, connected_at="now()"):
        conn.execute("TRUNCATE audit_log")
        for one_org in orgs:
            conn.execute(
                "INSERT INTO assistant_connection(id, org_id, identity_id, client_id, client_name, "
                f"created_at, connected_at) VALUES(%s,%s,%s,%s,'Desk',now(),{connected_at})",
                (uuid4(), one_org.org_id, person, "https://assistant.example/client.json"),
            )

    def ended():
        assert connections(conn) == 0
        rows = conn.execute(
            "SELECT org_id, after->>'client_host' FROM audit_log "
            "WHERE action='assistant.disconnected'"
        ).fetchall()
        assert {r[1] for r in rows} <= {"assistant.example"}
        return sorted(str(r[0]) for r in rows)

    both = sorted([str(org.org_id), str(second.org_id)])
    with correlation_context("assistants-test"):
        for end in (
            lambda: store(conn).revoke_all(person),
            lambda: store(conn).revoke_others(person, uuid4()),
            lambda: assistants._sweep(conn, datetime.now(UTC)),
        ):
            connected(org, second)
            with conn.transaction():
                end()
            assert ended() == both

        connected(org)
        assistants.set_switch(conn, org.org_id, person, False)
        assert ended() == [str(org.org_id)]

        connected(org, connected_at="NULL")  # never used, so never announced as connected
        store(conn).revoke_all(person)
        assert ended() == []

        connected(second)
        with tenant_transaction(conn, Scope(org.org_id)):
            delete_assistant_connections(conn, person)
            left = conn.execute("SELECT current_setting('app.org_id')").fetchone()[0]
        assert left == str(org.org_id)  # the caller goes on in its own tenant
        assert ended() == [str(second.org_id)]


def test_a_reset_during_a_consent_leaves_no_connection(world, monkeypatch):
    """The client's own server decides how long its document takes, so a reset fits in there."""
    conn, _, person, clients = world
    fetch = clients.fetch

    def reset_meanwhile(client_id):
        store(conn).revoke_all(person)
        return fetch(client_id)

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            monkeypatch.setattr(clients, "fetch", reset_meanwhile)
            assert (await consent(browser)).status_code == 401
            assert connections(conn) == 0

    run(scenario)


def test_a_reset_waits_for_a_consent_being_written_and_ends_it(world):
    conn, org, person, clients = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)

    run(scenario)
    session_id = conn.execute(
        "SELECT id FROM auth_session WHERE identity_id = %s AND revoked_at IS NULL", (person,)
    ).fetchone()[0]
    request = assistants.check_request(query(), clients)

    def reset():
        with psycopg.connect(connection_url(conn), autocommit=True) as other:
            store(other).revoke_all(person)

    thread = threading.Thread(target=reset)
    with psycopg.connect(connection_url(conn)) as writer:
        writer.execute("SELECT 1")  # opens the transaction, so consent() does not commit its own
        assistants.consent(writer, session_id, org.org_id, person, request)
        thread.start()
        thread.join(timeout=0.5)
        assert thread.is_alive()
        writer.commit()
    thread.join(timeout=30)
    assert connections(conn) == 0


def test_an_identity_that_must_still_enrol_is_refused(world):
    conn, _, person, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            tokens = await connect(browser)
        conn.execute("UPDATE identity SET privileged_role_grants = 1 WHERE id = %s", (person,))
        assert (await use(tokens["access_token"])).status_code == 401
        assert (await token(**refresh_form(tokens["refresh_token"]))).status_code == 400

    run(scenario)


def test_withdrawal_and_deletion_delete_connections(world):
    conn, org, _, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            await connect(browser)

    run(scenario)
    provisioning.withdraw(conn, org_code="FIRST")
    assert connections(conn) == 0

    other = create(conn, "SECOND", "second@example.test")
    switch(conn, other)
    conn.execute(
        "INSERT INTO assistant_connection (id, org_id, identity_id, client_id, client_name, "
        "created_at) VALUES (%s, %s, %s, 'https://a.example/c', 'a', now())",
        (uuid4(), other.org_id, admin_id(conn, "second@example.test")),
    )
    conn.execute(
        "UPDATE organization_code SET suspended_at = now() - interval '400 days' WHERE org_id = %s",
        (other.org_id,),
    )
    deletion.delete(conn, "SECOND", "test")
    assert connections(conn) == 0


def test_a_bearer_token_is_not_a_session(world):
    """P8: browser routes ignore the header; the cookieless routes ignore the cookie."""
    conn, org, _, _ = world

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            tokens = await connect(browser)
            bearer = {"Authorization": f"Bearer {tokens['access_token']}"}
            # A valid cookie on a cookieless route gives nothing.
            assert (await browser.get("/api/v1/mcp")).status_code == 401
            seen = await browser.get("/api/v1/mcp", headers=bearer)
            assert seen.json()["cookie_session"] is False
            # No CSRF token is asked of the three cookieless routes, and only of them.
            assert (await browser.post("/api/v1/mcp", headers=bearer)).status_code == 200
            assert (await browser.post("/api/v1/oauth/token", data={})).status_code == 400
            assert (await browser.post("/api/v1/oauth/revoke", data={})).status_code == 400
            for path in ("/api/v1/oauth/consent", "/api/v1/oauth/request"):
                refused = await browser.post(path, json={"query": query()})
                assert refused.status_code == 403 and "CSRF" in refused.json()["detail"], path
            deleted = await browser.delete(f"{OWN}/{uuid4()}")
            assert deleted.status_code == 403
            assert (await browser.put(SWITCH, json={"enabled": True})).status_code == 403

        async with client(app) as anonymous:
            await anonymous.get("/api/v1/auth/csrf")
            walked, others = 0, []
            for route, operations in app.openapi()["paths"].items():
                if not route.startswith("/api/v1") or route in PUBLIC:
                    continue
                path = re.sub(r"\{[^}]+\}", lambda _: str(uuid4()), route)
                for method in operations:
                    with_token = await anonymous.request(
                        method, path, headers=bearer | headers(anonymous, str(uuid4()))
                    )
                    without = await anonymous.request(
                        method, path, headers=headers(anonymous, str(uuid4()))
                    )
                    # The token changes nothing. 422 is a route that validates its input before
                    # asking who is there; 404 is Google sign-in switched off.
                    if (
                        with_token.status_code != without.status_code
                        or with_token.status_code not in (401, 404, 422)
                    ):
                        others.append((method, route, with_token.status_code))
                    walked += with_token.status_code == 401
            assert others == []
            assert walked > 100

    run(scenario)


# Routes that need no session: they answer the same with or without a bearer token.
PUBLIC = {
    "/api/v1/auth/csrf",
    "/api/v1/auth/login",
    "/api/v1/auth/logout",
    "/api/v1/auth/reset",
    "/api/v1/auth/reset-request",
    "/api/v1/auth/google",
    "/api/v1/auth/google/start",
    "/api/v1/auth/google/callback",
    "/api/v1/invitations/accept",
    "/api/v1/invitations/by-token",
    "/api/v1/signup",
    "/api/v1/signup/config",
    "/api/v1/signup/resend",
    "/api/v1/signup/verify",
    "/api/v1/webhooks/email",
    "/api/v1/oauth/token",
    "/api/v1/oauth/revoke",
    "/api/v1/mcp",
}


def test_the_limits(world, monkeypatch):
    controlled(monkeypatch, ASSISTANT_CONSENT, 1)
    controlled(monkeypatch, ASSISTANT_TOKEN, 1)

    async def scenario():
        async with client(app) as browser:
            await signed_in(browser)
            first = await browser.post(
                "/api/v1/oauth/request", json={"query": query()}, headers=headers(browser)
            )
            assert first.status_code == 200
            over = await consent(browser)
            assert over.status_code == 429 and over.headers["retry-after"] == "60"
        await token(grant_type="x", client_id="y")
        limited = await revoke("x")
        assert limited.status_code == 429 and limited.headers["retry-after"] == "60"
        assert limited.json() == {"error": "temporarily_unavailable"}

    run(scenario)


def test_migration_down_and_up_keeps_the_organization(empty_database):
    path = ROOT / "migrations/20261226_0160_assistant_connections.py"
    spec = importlib.util.spec_from_file_location("assistants_migration", path)
    revision = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(revision)
    from flo.kernel.migrate import apply_migrations, discover_migrations

    with psycopg.connect(empty_database, autocommit=True) as conn:
        apply_migrations(discover_migrations(ROOT / "migrations"), empty_database)
        org = create(conn)
        columns = "org_id, code, display_name, retention_years"
        before = conn.execute(f"SELECT {columns} FROM organization_code").fetchall()  # noqa: S608
        revision.downgrade(conn)
        assert conn.execute("SELECT to_regclass('assistant_connection')").fetchone()[0] is None
        revision.upgrade(conn)
        assert conn.execute(f"SELECT {columns} FROM organization_code").fetchall() == before  # noqa: S608
        assert conn.execute(
            "SELECT ai_assistants FROM organization_code WHERE org_id = %s", (org.org_id,)
        ).fetchone() == (False,)
