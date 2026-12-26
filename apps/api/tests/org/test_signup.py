"""E18-S02: self-serve signup, verification and anti-abuse, through the real application."""

from __future__ import annotations

import asyncio
import logging
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.errors import UniqueViolation

from flo.api import internal
from flo.api import signup as signup_api
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity.local import LocalIdentityProvider
from flo.kernel.identity.mfa import MfaAccessRequirement, MfaService
from flo.kernel.identity.policy import disposable_domains, is_disposable_domain
from flo.kernel.logging import correlation_context
from flo.kernel.outbox import OutboxDispatcher, email_handler
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.identity.service import add_identity_membership
from flo.modules.org import signup
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.signup_support import (
    IP,
    PASSWORD,
    client,
    count,
    csrf_headers,
    form,
    outbox,
    post,
    rows,
    service,
    sign_up,
    token_of,
    verify,
    verify_body,
    with_service,
)
from tests.org.signup_support import signup_db as signup_db
from tests.org.test_bootstrap import admin_id, connection_url, create, mfa
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db

TEMPLATES = Path(__file__).resolve().parents[2] / "templates" / "email"


def observable(response):
    hidden = {"date", "x-correlation-id"}
    headers = [(k, v) for k, v in response.headers.multi_items() if k.lower() not in hidden]
    return response.status_code, headers, response.content


def signed_up(conn, email="new@acme.example", **changes) -> str:
    sign_up(email, **changes)
    return token_of([p for p in outbox(conn) if p.get("to") == email][-1])


def problem(response):
    body = response.json()
    return body["status"], body.get("checks"), body.get("detail")


def assert_link_invalid(response):
    assert problem(response) == (
        400,
        {"problem": "verification_link_invalid"},
        signup.LINK_INVALID_DETAIL,
    )


def test_happy_path_provisions_one_tenant_and_no_session(signup_db):
    conn = signup_db
    sign_up("New@Acme.Example", full_name="  Ada Admin  ")
    assert count(conn, "identity") == count(conn, "organization_code") == 0
    [payload] = outbox(conn)
    assert payload["to"] == "new@acme.example"
    assert payload["subject"] == "XLR8 FLO: Sign-Up Verification"
    assert payload["context"]["expires_hours"] == 24
    assert payload["context"]["verify_url"].startswith("https://xlr8flo.summello.com/verify?token=")
    assert rows(
        conn,
        "SELECT signup_id IS NOT NULL, org_id, identity_id, expires_at - created_at FROM outbox",
    ) == [(True, None, None, timedelta(hours=24))]

    response = verify(token_of(payload))
    assert (response.status_code, response.json()) == (200, {"status": "verified"})
    [(code, org_id)] = rows(conn, "SELECT code, org_id FROM organization_code")
    assert code.startswith("ACME-WORKS-") and len(code) == len("ACME-WORKS-") + 4
    identity = admin_id(conn, "new@acme.example")
    assert rows(conn, "SELECT display_name FROM identity") == [("Ada Admin",)]
    assert rows(conn, "SELECT identity_id, org_id FROM identity_membership") == [(identity, org_id)]
    assert mfa(conn).access_requirement(identity) is MfaAccessRequirement.ENROLL
    with tenant_transaction(conn, Scope(org_id)):
        assert count(conn, "role") > 0
        assert count(conn, "master_record") == 12
        assert count(conn, "workflow_definition") == 0
        audit = dict(
            rows(
                conn,
                "SELECT action, after FROM audit_log "
                "WHERE action IN ('org.bootstrap', 'org.self_serve_signup')",
            )
        )
    assert set(audit) == {"org.bootstrap", "org.self_serve_signup"}
    assert set(audit["org.self_serve_signup"]) == {"terms_version", "accepted_at", "signup_id"}
    assert audit["org.self_serve_signup"]["terms_version"] == "2026-12-draft"
    assert count(conn, "auth_session") == 0


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"full_name": "  "}, "full_name", "Enter your full name."),
        ({"full_name": "a" * 121}, "full_name", "Enter your full name."),
        ({"company": ""}, "company", "Enter your company name."),
        ({"company": "Ac\u0000me"}, "company", "Enter your company name."),
        ({"email": "nobody"}, "email", "Enter a valid work email."),
        ({"email": "a@b@acme.example"}, "email", "Enter a valid work email."),
        ({"email": "a@localhost"}, "email", "Enter a valid work email."),
    ],
)
def test_validation_messages(signup_db, changes, field, message):
    response = post("/api/v1/signup", form(**changes))
    assert response.status_code == 422
    assert response.json()["errors"] == [{"field": field, "message": message}]
    for table in ("signup_request", "identity", "organization", "outbox"):
        assert count(signup_db, table) == 0, table
    assert count(signup_db, "signup_rate_limit") > 0


def test_several_errors_in_request_order(signup_db):
    response = post("/api/v1/signup", {"full_name": "", "company": "", "email": "x"})
    assert [(e["field"], e["message"]) for e in response.json()["errors"]] == [
        ("full_name", "Enter your full name."),
        ("company", "Enter your company name."),
        ("email", "Enter a valid work email."),
    ]


@pytest.mark.parametrize("extra", [{"password": PASSWORD}, {"accept_terms": True}])
def test_signup_refuses_a_password_or_terms_field(signup_db, extra):
    response = post("/api/v1/signup", form(**extra))
    assert response.status_code == 422
    assert [e["field"] for e in response.json()["errors"]] == list(extra)
    for table in ("signup_request", "identity", "outbox"):
        assert count(signup_db, table) == 0, table
    assert count(signup_db, "signup_rate_limit") > 0


@pytest.mark.parametrize(
    ("changes", "field", "message"),
    [
        ({"password": PASSWORD + "\ud800"}, "password", "Enter a valid password."),
        ({"password": "short one"}, "password", "Use at least 15 characters."),
        ({"password": "p" * 257}, "password", "Use at most 256 characters."),
        ({"password": "password"}, "password", "Use at least 15 characters."),
        ({"accept_terms": False}, "accept_terms", "Agree to continue."),
        ({"accept_terms": "true"}, "accept_terms", "Agree to continue."),
        ({"accept_terms": 1}, "accept_terms", "Agree to continue."),
    ],
)
def test_verify_validation_keeps_the_link(signup_db, changes, field, message):
    conn = signup_db
    token = signed_up(conn)
    for candidate in (token, "unknown"):
        response = verify(candidate, **changes)
        assert response.status_code == 422
        assert response.json()["errors"] == [{"field": field, "message": message}]
    assert_link_invalid(verify("unknown"))
    assert count(conn, "identity") == 0
    assert verify(token).status_code == 200


def test_compromised_password_is_refused_at_verify(signup_db, monkeypatch):
    conn = signup_db
    token = signed_up(conn)
    with monkeypatch.context() as patched:
        patched.setattr(
            "flo.kernel.identity.policy.BreachBlocklist.contains", lambda self, value: True
        )
        response = verify(token)
    assert response.json()["errors"] == [
        {
            "field": "password",
            "message": "This password is too common or has appeared in a breach. Choose another.",
        }
    ]
    assert verify(token).status_code == 200


def test_only_the_link_holders_password_signs_in(signup_db):
    conn = signup_db
    theirs = "the attacker's own long passphrase"
    mine = "the link holder's long passphrase"
    assert post("/api/v1/signup", form(password=theirs)).status_code == 422
    assert verify(signed_up(conn), password=mine).status_code == 200

    async def sign_in(password):
        async with client() as browser:
            headers = await csrf_headers(browser)
            body = {"email": "new@acme.example", "password": password}
            return await browser.post("/api/v1/auth/login", json=body, headers=headers)

    assert asyncio.run(sign_in(mine)).status_code == 204
    assert asyncio.run(sign_in(theirs)).status_code == 401


def test_idn_domain_is_punycode_and_trailing_dot_stripped():
    assert signup.normalize_email(" A@Bücher.Example. ") == "a@xn--bcher-kva.example"


def test_disposable_domains_match_on_label_boundaries(signup_db):
    assert len(disposable_domains()) > 10_000
    assert is_disposable_domain("yopmail.com") and is_disposable_domain("a.yopmail.com")
    assert not is_disposable_domain("notyopmail.com")
    assert not is_disposable_domain("gmail.com")
    message = "Use your work email. We cannot create accounts for this email provider."
    for address in ("a@yopmail.com", "a@sub.yopmail.com"):
        response = post("/api/v1/signup", form(address))
        assert response.json()["errors"] == [{"field": "email", "message": message}]
    assert post("/api/v1/signup", form("a@notyopmail.com")).status_code == 202


def test_known_and_unknown_addresses_are_indistinguishable(signup_db, monkeypatch):
    conn = signup_db
    create(conn, "OLD", "active@acme.example")
    create(conn, "GONE", "off@acme.example")
    conn.execute(
        "UPDATE identity SET status = 'deactivated', deactivated_at = now() "
        "WHERE email = 'off@acme.example'"
    )
    sign_up("pending@acme.example")

    hashed: list[str] = []
    original = LocalIdentityProvider.hash_new_password

    async def spy(self, password):
        hashed.append("hash")
        return await original(self, password)

    slept: list[float] = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(LocalIdentityProvider, "hash_new_password", spy)
    monkeypatch.setattr(signup_api, "_SIGNUP_MIN_SECONDS", 60.0)
    monkeypatch.setattr(signup_api.asyncio, "sleep", sleep)
    addresses = [
        "fresh@acme.example",
        "pending@acme.example",
        "active@acme.example",
        "off@acme.example",
    ]
    seen = []
    for position, address in enumerate(addresses):
        seen.append(observable(post("/api/v1/signup", form(address), ip=f"198.51.100.{position}")))
    # The CSRF cookie is minted per browser; every other observable byte matches.
    assert len({(s, str(h), b) for s, h, b in seen}) == 1
    assert seen[0][0] == 202 and seen[0][2] == b""
    assert hashed == []
    assert len(slept) == 4 and all(50 < value <= 60 for value in slept)
    assert rows(conn, "SELECT email FROM signup_request ORDER BY email") == [
        ("fresh@acme.example",),
        ("pending@acme.example",),
    ]
    good = token_of(outbox(conn)[0])
    assert verify("unknown").status_code == 400 and hashed == ["hash"]
    assert verify(good).status_code == 200 and hashed == ["hash", "hash"]


def test_existing_account_is_told_once_a_day_and_deactivated_never(signup_db):
    conn = signup_db
    create(conn, "OLD", "active@acme.example")
    create(conn, "GONE", "off@acme.example")
    conn.execute(
        "UPDATE identity SET status = 'deactivated', deactivated_at = now() "
        "WHERE email = 'off@acme.example'"
    )
    for address in ("active@acme.example", "active@acme.example", "off@acme.example"):
        sign_up(address)
    [notice] = outbox(conn, "signup-existing-v1")
    assert notice["to"] == "active@acme.example"
    assert notice["context"] == {"sign_in_url": "https://xlr8flo.summello.com/sign-in"}
    assert count(conn, "signup_request") == 0

    tomorrow = datetime.now(UTC) + timedelta(days=1)
    body = signup.SignupRequest(**form("active@acme.example"))
    with_service(conn, lambda s: asyncio.run(s.request(body)), clock=lambda: tomorrow)
    assert len(outbox(conn, "signup-existing-v1")) == 2


def test_signup_outbox_works_without_bypassrls(signup_db):
    conn = signup_db
    create(conn, "OLD", "active@acme.example")
    role = sql.Identifier(f"signup_app_{uuid4().hex}")
    conn.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(role))
    conn.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
    conn.execute(sql.SQL("GRANT ALL ON ALL TABLES IN SCHEMA public TO {}").format(role))
    conn.execute(sql.SQL("GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO {}").format(role))

    def request_as_app(address):
        with (
            psycopg.connect(connection_url(conn), autocommit=True) as own,
            correlation_context("signup-test"),
        ):
            own.execute(sql.SQL("SET ROLE {}").format(role))
            asyncio.run(service(own).request(signup.SignupRequest(**form(address))))

    try:
        for address in ("active@acme.example", "new@acme.example") * 2:
            request_as_app(address)
        assert len(outbox(conn, "signup-existing-v1")) == 1
        assert len(outbox(conn)) == 1
        # Superseding an expired request deletes its unsent link under the app role too.
        later = datetime.now(UTC) + timedelta(days=2)
        with psycopg.connect(connection_url(conn), autocommit=True) as own:
            own.execute(sql.SQL("SET ROLE {}").format(role))
            with correlation_context("signup-test"):
                body = signup.SignupRequest(**form("new@acme.example"))
                asyncio.run(service(own, clock=lambda: later).request(body))
        assert len(outbox(conn)) == 1
    finally:
        conn.execute(sql.SQL("DROP OWNED BY {}").format(role))
        conn.execute(sql.SQL("DROP ROLE {}").format(role))


@pytest.mark.parametrize("email", [None, "", "   ", 7])
def test_a_blank_or_non_string_email_still_counts(signup_db, email):
    with_service(signup_db, lambda s: s.throttle("signup", IP, email))
    assert rows(signup_db, "SELECT dimension FROM signup_rate_limit ORDER BY 1") == [
        ("email",),
        ("ip",),
    ]


def test_password_is_never_stored_or_logged(signup_db, caplog):
    conn = signup_db
    password = "ｆｕｌｌwidth secret passphrase"
    with caplog.at_level(logging.DEBUG):
        token = signed_up(conn)
        assert verify(token, password=password).status_code == 200
    stored = str(rows(conn, "SELECT * FROM signup_request")) + str(
        rows(conn, "SELECT payload FROM outbox")
    )
    for secret in (password, unicodedata.normalize("NFKC", password)):
        assert secret not in stored and secret not in caplog.text
    for secret in (token, "new@acme.example", "Ada Admin", "Acme Works"):
        assert secret not in "".join(
            r.getMessage() for r in caplog.records if r.name.startswith("flo.")
        )
    assert rows(
        conn,
        "SELECT count(*) FROM information_schema.columns "
        "WHERE table_name = 'signup_request' AND column_name LIKE '%%password%%'",
    ) == [(0,)]


def test_ip_limit_answers_429_with_retry_after_and_counts_invalid_attempts(signup_db):
    conn = signup_db
    for number in range(5):
        assert post("/api/v1/signup", {"email": f"x{number}@d{number}.example"}).status_code == 422
    limited = post("/api/v1/signup", form())
    assert limited.status_code == 429
    assert 3500 < int(limited.headers["retry-after"]) <= 3600
    assert count(conn, "signup_request") == 0 and count(conn, "outbox") == 0
    # an unknown field and unparseable JSON are still counted, and still limited
    assert post("/api/v1/signup", form(org_id=str(uuid4()))).status_code == 429
    assert post("/api/v1/signup", form(), ip="198.51.100.9").status_code == 202


def test_domain_limit_answers_429_on_the_twenty_first(signup_db):
    for number in range(20):
        response = post(
            "/api/v1/signup", {"email": f"p{number}@busy.example"}, ip=f"10.0.0.{number}"
        )
        assert response.status_code == 422
    response = post("/api/v1/signup", form("p99@busy.example"), ip="10.0.1.1")
    assert response.status_code == 429 and "retry-after" in response.headers
    assert post("/api/v1/signup", form("p@other.example"), ip="10.0.1.1").status_code == 202


def test_email_limit_is_silent_and_windows_expire(signup_db, monkeypatch):
    conn = signup_db
    handled: list[str] = []
    original = signup.SignupService.request

    async def spy(self, body):
        handled.append(body.email)
        await original(self, body)

    monkeypatch.setattr(signup.SignupService, "request", spy)
    responses = [post("/api/v1/signup", form(), ip=f"10.1.0.{n}") for n in range(4)]
    assert len({(r.status_code, r.content) for r in responses}) == 1
    assert responses[0].status_code == 202
    assert len(handled) == 3  # the fourth was dropped without a word
    assert count(conn, "signup_request") == 1
    assert len(outbox(conn)) == 1
    later = datetime.now(UTC) + timedelta(hours=1, seconds=5)
    assert (
        with_service(
            conn,
            lambda s: s.throttle("signup", "10.1.0.0", "new@acme.example"),
            clock=lambda: later,
        )
        is False
    )
    # expired counter rows were swept
    assert count(conn, "signup_rate_limit") == 3


def test_resend_and_verify_have_their_own_buckets(signup_db):
    conn = signup_db
    token = signed_up(conn)
    for _ in range(5):
        assert post("/api/v1/signup/resend", {"email": "new@acme.example"}).status_code == 202
    over = post("/api/v1/signup/resend", {"email": "new@acme.example"})
    assert over.status_code == 429 and "retry-after" in over.headers
    for _ in range(30):
        assert_link_invalid(verify("nope"))
    limited = verify(token)
    assert_link_invalid(limited)
    assert "retry-after" not in limited.headers
    assert verify(token, ip="198.51.100.77").status_code == 200


def expire(conn, email):
    """Move a request and its links into the past, as a day's wait would."""

    conn.execute(
        "UPDATE signup_request SET expires_at = created_at + interval '1 microsecond' "
        "WHERE email = %s",
        (email,),
    )
    conn.execute(
        "UPDATE signup_token t SET expires_at = r.expires_at FROM signup_request r "
        "WHERE r.id = t.request_id AND r.email = %s",
        (email,),
    )


def at(conn, seconds, action):
    later = datetime.now(UTC) + timedelta(seconds=seconds)
    return with_service(conn, action, clock=lambda: later)


def resend_at(conn, seconds, email="new@acme.example"):
    at(conn, seconds, lambda s: s.resend(email))


def request_at(conn, seconds, email="new@acme.example"):
    body = signup.SignupRequest(**form(email))
    at(conn, seconds, lambda s: asyncio.run(s.request(body)))


def links(conn):
    return [token_of(payload) for payload in outbox(conn)]


def test_unknown_used_and_expired_links_answer_alike(signup_db):
    conn = signup_db
    live = signed_up(conn)
    expired = signed_up(conn, "late@acme.example")
    expire(conn, "late@acme.example")
    assert verify(live).status_code == 200
    bodies = []
    for token in ("unknown", "", "né", expired, live):
        response = verify(token)
        assert_link_invalid(response)
        body = response.json()
        body.pop("correlation_id")
        bodies.append(body)
    assert all(body == bodies[0] for body in bodies)
    assert count(conn, "organization_code") == 1


def test_a_token_past_its_own_expiry_is_refused(signup_db):
    conn = signup_db
    token = signed_up(conn)
    conn.execute("UPDATE signup_token SET expires_at = created_at + interval '1 microsecond'")
    assert_link_invalid(verify(token))


@pytest.mark.parametrize("first", [0, 1])
def test_a_repeat_signup_adds_a_link_and_either_one_consumes_the_request(signup_db, first):
    conn = signup_db
    old = signed_up(conn, full_name="Ada Admin")
    before = rows(conn, "SELECT * FROM signup_request")
    request_at(conn, 1)  # inside the interval: nothing at all
    assert rows(conn, "SELECT * FROM signup_request") == before
    assert links(conn) == [old] and count(conn, "signup_token") == 1

    later = datetime.now(UTC) + timedelta(seconds=61)
    body = signup.SignupRequest(**form(full_name="Mallory", company="Evil"))
    with_service(conn, lambda s: asyncio.run(s.request(body)), clock=lambda: later)
    assert rows(conn, "SELECT full_name, company FROM signup_request") == [
        ("Ada Admin", "Acme Works")
    ]
    tokens = links(conn)
    assert len(tokens) == 2 == count(conn, "signup_token") and tokens[0] == old
    assert verify(tokens[first]).status_code == 200
    assert_link_invalid(verify(tokens[1 - first]))
    assert count(conn, "organization_code") == 1


def test_resend_adds_a_link_after_the_interval_and_stops_at_five(signup_db):
    conn = signup_db
    old = signed_up(conn)
    assert post("/api/v1/signup/resend", {"email": "new@acme.example"}).status_code == 202
    assert links(conn) == [old]
    resend_at(conn, 61, "NEW@acme.example")
    assert len(links(conn)) == 2 and links(conn)[0] == old
    for minute in range(2, 8):
        resend_at(conn, 61 * minute)
    assert len(links(conn)) == 5 == count(conn, "signup_token")
    keys = [key for (key,) in rows(conn, "SELECT idempotency_key FROM outbox")]
    assert len(set(keys)) == 5 and not any(token in "".join(keys) for token in links(conn))
    assert verify(old).status_code == 200
    for address in ("new@acme.example", "nobody@acme.example", "not an address"):
        assert post("/api/v1/signup/resend", {"email": address}).status_code == 202
    assert count(conn, "signup_token") == 5


@pytest.mark.parametrize(("minutes_left", "sent"), [(59, 1), (61, 2)])
def test_a_link_never_outlives_the_request(signup_db, minutes_left, sent):
    conn = signup_db
    signed_up(conn)
    resend_at(conn, 24 * 3600 - minutes_left * 60)
    assert len(outbox(conn)) == sent == count(conn, "signup_token")
    assert rows(
        conn,
        "SELECT count(*) FROM outbox o JOIN signup_token t ON t.created_at = o.created_at "
        "JOIN signup_request r ON r.id = t.request_id "
        "WHERE o.expires_at = t.expires_at AND t.expires_at = r.expires_at",
    ) == [(sent,)]
    if sent == 2:
        assert outbox(conn)[1]["context"]["expires_hours"] == 1


def test_every_link_dies_with_the_request(signup_db):
    conn = signup_db
    signed_up(conn)
    resend_at(conn, 61)
    day = 24 * 3600 + 1
    for token in links(conn):
        later = datetime.now(UTC) + timedelta(seconds=day)
        body = signup.SignupVerifyRequest(**verify_body(token))
        with pytest.raises(ProblemError) as refused:
            with_service(conn, lambda s: asyncio.run(s.verify(body)), clock=lambda: later)
        assert refused.value.code is ErrorCode.BAD_REQUEST


def test_a_signup_after_expiry_supersedes_the_old_request(signup_db):
    conn = signup_db
    old = signed_up(conn)
    expire(conn, "new@acme.example")
    new = signed_up(conn)
    assert new != old and links(conn) == [new]  # the dead request's unsent link went
    assert rows(
        conn, "SELECT superseded_at IS NOT NULL FROM signup_request ORDER BY created_at"
    ) == [(True,), (False,)]
    assert_link_invalid(verify(old))
    assert verify(new).status_code == 200


def race(conn, actions):
    barrier = Barrier(len(actions))

    def run(action):
        def waiting(service):
            barrier.wait(timeout=10)
            try:
                asyncio.run(action(service))
            except ProblemError as error:
                return str(error.code)
            return "ok"

        return with_service(conn, waiting)

    with ThreadPoolExecutor(len(actions)) as pool:
        return sorted(pool.map(run, actions))


def test_two_concurrent_verifies_make_exactly_one_tenant(signup_db, monkeypatch):
    conn = signup_db
    provisioned: list[str] = []
    original = signup.SignupService._provision

    async def spy(self, company, email, **how):
        provisioned.append(email)
        return await original(self, company, email, **how)

    monkeypatch.setattr(signup.SignupService, "_provision", spy)
    signed_up(conn)
    resend_at(conn, 61)
    bodies = [signup.SignupVerifyRequest(**verify_body(token)) for token in links(conn)]
    results = race(conn, [lambda s, body=body: s.verify(body) for body in bodies])
    assert results == sorted([str(ErrorCode.BAD_REQUEST), "ok"])
    assert count(conn, "organization_code") == 1
    assert len(provisioned) == 1  # the loser stops at the request's row lock


def test_two_concurrent_repeat_signups_add_one_link(signup_db):
    conn = signup_db
    signed_up(conn)
    later = datetime.now(UTC) + timedelta(seconds=61)
    body = signup.SignupRequest(**form())

    def action(service):
        service._clock = lambda: later
        return service.request(body)

    assert race(conn, [action, action]) == ["ok", "ok"]
    assert count(conn, "signup_request") == 1 and count(conn, "signup_token") == 2


@pytest.mark.parametrize("membership", [True, False])
def test_address_registered_after_signup_gets_no_tenant(signup_db, membership):
    conn = signup_db
    token = signed_up(conn)
    create(conn, "OTHER", "new@acme.example")
    identity = admin_id(conn, "new@acme.example")
    if not membership:  # an active identity with no membership is never attached
        conn.execute("DELETE FROM identity_membership WHERE identity_id = %s", (identity,))
    before = rows(conn, "SELECT password_hash FROM identity")
    memberships = count(conn, "identity_membership")

    assert_link_invalid(verify(token))
    assert count(conn, "organization_code") == 1
    assert count(conn, "identity_membership") == memberships
    assert rows(conn, "SELECT password_hash FROM identity") == before
    assert rows(conn, "SELECT verified_at IS NOT NULL FROM signup_request") == [(True,)]


def test_concurrent_signups_leave_one_live_row(signup_db):
    conn = signup_db
    barrier = Barrier(2)

    def run(_):
        def action(service):
            barrier.wait(timeout=10)
            asyncio.run(service.request(signup.SignupRequest(**form())))

        with_service(conn, action)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(run, range(2)))
    live = "verified_at IS NULL AND superseded_at IS NULL"
    assert rows(conn, f"SELECT count(*) FROM signup_request WHERE {live}") == [(1,)]
    assert len(outbox(conn)) == 1
    # the database backstop, without the service's lock
    with pytest.raises(UniqueViolation):
        conn.execute(
            "INSERT INTO signup_request (id, email, full_name, company, terms_version, "
            "created_at, last_sent_at, expires_at) SELECT gen_random_uuid(), email, full_name, "
            "company, terms_version, created_at, last_sent_at, expires_at "
            f"FROM signup_request WHERE {live}"
        )


def test_colliding_company_names_and_codes(signup_db, monkeypatch):
    conn = signup_db
    create(conn, "ACME-WORKS-AAAA", "taken@acme.example")
    suffixes = iter(["AAAA", "BBBB"])
    monkeypatch.setattr(signup, "_suffix", lambda: next(suffixes))
    assert verify(signed_up(conn)).status_code == 200
    assert ("ACME-WORKS-BBBB",) in rows(conn, "SELECT code FROM organization_code")

    second = iter(["BBBB", "CCCC"])
    monkeypatch.setattr(signup, "_suffix", lambda: next(second))
    assert verify(signed_up(conn, "two@acme.example")).status_code == 200
    assert ("ACME-WORKS-CCCC",) in rows(conn, "SELECT code FROM organization_code")


def test_five_code_collisions_answer_503_and_keep_the_link(signup_db, monkeypatch, caplog):
    conn = signup_db
    create(conn, "ACME-WORKS-AAAA", "taken@acme.example")
    monkeypatch.setattr(signup, "_suffix", lambda: "AAAA")
    token = signed_up(conn)
    response = verify(token)
    assert response.status_code == 503
    assert "signup.code_exhausted" in caplog.text
    assert count(conn, "organization_code") == 1
    assert rows(conn, "SELECT verified_at FROM signup_request") == [(None,)]
    monkeypatch.setattr(signup, "_suffix", lambda: "DDDD")
    assert verify(token).status_code == 200


def test_member_of_the_generated_code_is_refused_not_retried(signup_db, monkeypatch):
    conn = signup_db
    token = signed_up(conn)
    create(conn, "ACME-WORKS-AAAA", "new@acme.example")
    monkeypatch.setattr(signup, "_suffix", lambda: "AAAA")
    assert_link_invalid(verify(token))
    assert count(conn, "organization_code") == 1


@pytest.mark.parametrize(
    ("company", "stem"),
    [("Acme & Sons, Ltd.", "ACME-SONS-LTD"), ("3M", "ORG-3M"), ("株式会社", "ORG")],
)
def test_organization_code_shape(monkeypatch, company, stem):
    monkeypatch.setattr(signup, "_suffix", lambda: "AB23")
    assert signup.organization_code(company) == f"{stem}-AB23"
    assert len(signup.organization_code("x" * 120)) == 32


def test_dispatcher_delivers_signup_rows_and_sweeps_expired_ones(signup_db):
    conn = signup_db
    signed_up(conn)
    sent: list[str] = []

    class Sender:
        def send(self, to, template, *_, **__):
            sent.append(template)
            return "provider-1"

    OutboxDispatcher(conn, {"email": email_handler(Sender())}, random_fraction=lambda: 0.0).run()
    assert sent == ["signup-verify-v1"]
    assert rows(conn, "SELECT state FROM outbox") == [("sent",)]

    signed_up(conn, "stale@acme.example")
    conn.execute(
        "UPDATE outbox SET created_at = now() - interval '2 days', "
        "expires_at = now() - interval '1 day' WHERE state = 'pending'"
    )
    OutboxDispatcher(conn, {"email": email_handler(Sender())}, random_fraction=lambda: 0.0).run()
    assert sent == ["signup-verify-v1"]
    assert rows(conn, "SELECT state FROM outbox") == [("sent",)]


def test_housekeeping_removes_old_requests_only(signup_db):
    conn = signup_db
    signed_up(conn)
    later = datetime.now(UTC) + timedelta(days=9)
    with_service(conn, lambda s: s.throttle("signup", "10.9.9.9"), clock=lambda: later)
    assert count(conn, "signup_request") == count(conn, "outbox") == 0


def test_removed_requests_still_count_in_the_months_email_total(signup_db):
    """E30-S13 P12: the mail went out, so the provider's monthly quota was used."""
    conn = signup_db
    for name in ("one", "two", "unsent"):
        signed_up(conn, f"{name}@acme.example")
    conn.execute(
        "UPDATE outbox SET state = 'sent', provider_message_id = 'm', sent_at = now() "
        "WHERE payload->>'to' <> 'unsent@acme.example'"
    )
    # one of the two went out just before the month began
    conn.execute(
        "UPDATE outbox SET sent_at = date_trunc('month', now() AT TIME ZONE 'UTC') "
        "AT TIME ZONE 'UTC' - interval '1 second' WHERE payload->>'to' = 'two@acme.example'"
    )
    now = datetime.now(UTC)
    settings = Settings(database_url=connection_url(conn))
    assert asyncio.run(internal._email_sends_month(settings, now)) == 1

    at(conn, 20 * 86400, lambda s: s.throttle("signup", "10.9.9.9"))
    assert count(conn, "signup_request") == count(conn, "outbox") == 0
    assert asyncio.run(internal._email_sends_month(settings, now)) == 1
    before = now.replace(day=1) - timedelta(days=1)
    assert rows(conn, "SELECT month, sent FROM email_sent_removed ORDER BY month") == [
        (before.date().replace(day=1), 1),
        (now.date().replace(day=1), 1),
    ]
    # a second sweep adds to the month
    signed_up(conn, "three@acme.example")
    conn.execute("UPDATE outbox SET state='sent', provider_message_id='m', sent_at=now()")
    at(conn, 40 * 86400, lambda s: s.throttle("signup", "10.9.9.9"))
    assert asyncio.run(internal._email_sends_month(settings, now)) == 2


def test_flag_off_is_an_unknown_path(signup_db, monkeypatch):
    monkeypatch.setenv("FLO_SIGNUP_ENABLED", "false")

    def shape(response):
        body = response.json()
        return response.status_code, {
            k: v for k, v in body.items() if k not in {"correlation_id", "instance"}
        }

    key = {"Idempotency-Key": str(uuid4())}  # an unknown POST asks for one before its 404
    unknown = shape(post("/api/v1/nothing-here", {}, headers=key))
    assert unknown[0] == 404
    for path in ("/api/v1/signup", "/api/v1/signup/resend", "/api/v1/signup/verify"):
        assert shape(post(path, {})) == unknown, path
        assert shape(post(path, {"org_id": "x"})) == unknown, path

    async def config():
        async with client() as browser:
            return await browser.get("/api/v1/signup/config")

    response = asyncio.run(config())
    assert (response.status_code, response.json()) == (
        200,
        {"enabled": False, "trial": None},
    )
    assert count(signup_db, "signup_rate_limit") == 0


@pytest.mark.parametrize("requirement", ["enrollment", "verification", "selection"])
def test_half_finished_sessions_can_still_sign_up(signup_db, monkeypatch, requirement):
    conn = signup_db
    create(conn, "ONE", "admin@example.test")
    identity = admin_id(conn)
    password = "disposable bootstrap test passphrase"
    if requirement == "selection":
        other = create(conn, "TWO", "other@example.test")
        add_identity_membership(conn, identity, other.org_id)
        monkeypatch.setattr(MfaService, "access_requirement", lambda *_: MfaAccessRequirement.NONE)
    elif requirement == "verification":
        monkeypatch.setattr(
            MfaService, "access_requirement", lambda *_: MfaAccessRequirement.VERIFY
        )

    async def run():
        async with client() as browser:
            headers = await csrf_headers(browser)
            login = await browser.post(
                "/api/v1/auth/login",
                json={"email": "admin@example.test", "password": password},
                headers=headers,
            )
            assert login.status_code == 204
            headers = await csrf_headers(browser)
            blocked = await browser.get("/api/v1/auth/sessions")
            signed = await browser.post("/api/v1/signup", json=form(), headers=headers)
            config = await browser.get("/api/v1/signup/config")
            resend = await browser.post(
                "/api/v1/signup/resend", json={"email": "a@acme.example"}, headers=headers
            )
            verified = await browser.post(
                "/api/v1/signup/verify", json=verify_body("x"), headers=headers
            )
            return blocked, signed, config, resend, verified

    blocked, signed, config, resend, verified = asyncio.run(run())
    assert blocked.status_code == 403  # the session really is half-finished
    assert (signed.status_code, config.status_code, resend.status_code) == (202, 200, 202)
    assert verified.status_code == 400


def test_email_fixtures_name_their_variables():
    verify_html = (TEMPLATES / "signup_verify.html").read_text()
    for text in ('<a href="{{ verify_url }}">', "{{ expires_hours }} hours", "only once"):
        assert text in verify_html
    existing = (TEMPLATES / "signup_existing.html").read_text()
    assert '<a href="{{ sign_in_url }}">' in existing and "ignore this email" in existing
    assert "reset" not in existing.casefold()
