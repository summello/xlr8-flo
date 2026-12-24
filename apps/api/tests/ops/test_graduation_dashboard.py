"""E20-S06, OPS-002/TEN-003: the operator graduation read, its access rule and its status words."""

import asyncio
from datetime import UTC, datetime
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pyotp
import pytest

from flo.api.health import app
from flo.api.operator import require_operator
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.session import SessionRecord
from flo.modules.identity.models import BASELINE_ROLE_PERMISSIONS
from flo.modules.ops.graduation import GRADUATION_TRIGGERS, dashboard
from tests.isolation.test_real_sessions import client, headers, login
from tests.notifications.conftest import bootstrap_db as bootstrap_db
from tests.notifications.conftest import empty_database as empty_database
from tests.notifications.conftest import header_db as header_db
from tests.notifications.conftest import member, rows, tx
from tests.ops.test_graduation_table import plan_rows

URL = "/api/v1/operator/graduation"
UNKNOWN = "/api/v1/operator/nope"
ADMIN = "admin@example.test"


@pytest.fixture(autouse=True)
def no_operator_from_the_environment(monkeypatch):
    monkeypatch.delenv("OPERATOR_EMAILS", raising=False)


def state(db, metric, *, current, step, share=None, error=None, age="0 minutes", unit="bytes"):
    with tx(db):
        db[0].execute(
            "INSERT INTO platform_quota_state (metric, current, trigger_value, limit_value, unit, "
            "share_percent, step, error, measured_at, updated_at) VALUES "
            "(%s, %s, 100, 200, %s, %s, %s, %s, now() - %s::interval, now())",
            (metric, current, unit, share, step, error, age),
        )


def get(*, email=ADMIN, enroll=True, path=URL):
    async def scenario():
        async with client(app) as browser:
            await login(browser, email=email, enroll=enroll)
            return await browser.get(path)

    return asyncio.run(scenario())


def test_an_empty_operator_list_is_nobody(header_db):
    assert get().status_code == 404


def test_a_listed_email_matches_case_insensitively(header_db, monkeypatch):
    monkeypatch.setenv("OPERATOR_EMAILS", "  other@example.test\n ADMIN@Example.TEST ")
    response = get()
    assert response.status_code == 200, response.text
    assert response.json()["customers"] == {
        "current": 0,
        "target": 10,
        "reason": None,
    }
    assert response.json()["mau"] == {
        "current": 1,
        "target": 200,
        "reason": None,
        "window_days": 30,
    }


def test_a_listed_identity_that_never_enrolled_mfa_gets_404(header_db, monkeypatch):
    conn = header_db[0]
    user = member(header_db, "plain@example.test")
    with tx(header_db):  # no grant, so no MFA requirement: login stamps mfa_verified_at anyway
        conn.execute("DELETE FROM user_role WHERE user_id = %s", (user,))
        conn.execute("UPDATE identity SET privileged_role_grants = 0 WHERE id = %s", (user,))
    monkeypatch.setenv("OPERATOR_EMAILS", "plain@example.test")
    assert get(email="plain@example.test", enroll=False).status_code == 404


def test_a_session_without_verified_mfa_gets_404(header_db, monkeypatch):
    monkeypatch.setenv("OPERATOR_EMAILS", ADMIN)

    async def enrol():
        async with client(app) as browser:
            await login(browser)
            return await browser.get(URL)

    assert asyncio.run(enrol()).status_code == 200  # the factor is enrolled from here on
    admin = header_db[3]

    def check(verified_at):
        session = SessionRecord(
            id=uuid4(),
            identity_id=admin,
            created_at=datetime.now(UTC),
            last_seen_at=datetime.now(UTC),
            last_auth_at=datetime.now(UTC),
            mfa_verified_at=verified_at,
            idle_expires_at=datetime.now(UTC),
            absolute_expires_at=datetime.now(UTC),
            ip_prefix=None,
            user_agent="t",
        )
        request = SimpleNamespace(state=SimpleNamespace(session=session))
        require_operator(request, Settings())

    check(datetime.now(UTC))
    with pytest.raises(ProblemError) as refused:
        check(None)
    assert refused.value.code is ErrorCode.NOT_FOUND


def test_a_session_that_owes_mfa_learns_nothing(header_db, monkeypatch):
    monkeypatch.setenv("OPERATOR_EMAILS", ADMIN)

    async def scenario():
        async with client(app) as browser:
            await login(browser, enroll=False)
            return await browser.get(URL), await browser.get(UNKNOWN)

    ours, unknown = asyncio.run(scenario())
    assert ours.status_code == unknown.status_code == 403
    assert ours.headers["www-authenticate"] == unknown.headers["www-authenticate"] == "mfa-enroll"
    assert {k: v for k, v in ours.json().items() if k not in ("correlation_id", "instance")} == {
        k: v for k, v in unknown.json().items() if k not in ("correlation_id", "instance")
    }


def test_no_session_gets_401(header_db, monkeypatch):
    monkeypatch.setenv("OPERATOR_EMAILS", ADMIN)

    async def scenario():
        async with client(app) as browser:
            return await browser.get(URL)

    assert asyncio.run(scenario()).status_code == 401


def test_every_tenant_role_gets_404(header_db, monkeypatch):
    conn, org = header_db[0], header_db[1]
    monkeypatch.setenv("OPERATOR_EMAILS", "operator@elsewhere.test")

    async def scenario():
        for index, role in enumerate(sorted(BASELINE_ROLE_PERMISSIONS)):
            email = f"r{index}@example.test"
            user = member(header_db, email)
            with tx(header_db):
                conn.execute("DELETE FROM user_role WHERE user_id = %s", (user,))
                granted = conn.execute(
                    "INSERT INTO user_role(id,org_id,user_id,role_id,scope_type,scope_id) "
                    "SELECT gen_random_uuid(),%s,%s,id,'org',%s FROM role "
                    "WHERE org_id=%s AND code=%s",
                    (org, user, org, org, str(role)),
                )
                assert granted.rowcount == 1, role
            # enrolled and verified, so only the allow-list stands between them and the figures
            with tx(header_db):
                conn.execute(
                    "UPDATE identity SET privileged_role_grants = 1 WHERE id = %s", (user,)
                )
            async with client(app) as browser:
                await login(browser, email=email)
                response = await browser.get(URL)
            assert response.status_code == 404, (role, response.text)

    asyncio.run(scenario())


def test_the_body_names_no_tenant_and_the_rows_are_the_plan(header_db, monkeypatch):
    monkeypatch.setenv("OPERATOR_EMAILS", ADMIN)
    response = get()
    assert response.status_code == 200, response.text
    for secret in (str(header_db[1]), str(header_db[2]), "First tenant", "SECOND", "example.test"):
        assert secret not in response.text
    triggers = response.json()["triggers"]
    assert [(r["label"], r["action"], r["cost"]) for r in triggers] == plan_rows()
    # trigger_text is the module's, not the plan's: Neon compute is 80 h on purpose (E19-S06 B2)
    assert [(r["id"], r["trigger_text"], r["owner"]) for r in triggers] == [
        (t.id, t.threshold_text, t.owner) for t in GRADUATION_TRIGGERS
    ]


def read(db):
    with tx(db):
        result = dashboard(db[0], mau_total=0)
    return result, {row.id: row for row in result.triggers}


@pytest.mark.parametrize(
    ("step", "status"),
    [
        (0, "within_limit"),
        (60, "watch"),
        (80, "warning"),
        (90, "act_now"),
        (100, "trigger_met"),
    ],
)
def test_status_is_the_stored_step_never_recomputed(header_db, step, status):
    # a share that would give a different step under any local threshold table
    state(header_db, "neon_storage", current=5, step=step, share=Decimal(95 if step < 90 else 5))
    row = read(header_db)[1]["neon_storage"]
    assert (row.status, row.step, row.stale, row.reason) == (status, step, False, None)


def test_unmeasured_rows_say_why_and_are_never_zero(header_db):
    state(header_db, "neon_compute", current=None, step=0, error="not_configured")
    state(header_db, "r2_storage", current=None, step=0, error="collector_failed")
    state(header_db, "email_sends", current=42, step=80, share=80, error="collector_failed")
    state(header_db, "artifact_registry", current=1, step=0, share=1, age="2 hours")
    result, by_id = read(header_db)
    reasons = {
        "neon_storage": "No reading has been taken yet.",
        "neon_compute": "This figure is not configured on the server.",
        "r2_storage": "Last reading failed. No earlier figure is available.",
        "ci_minutes": "GitHub Actions is unmetered for this public repository.",
        "cold_start_complaints": (
            "Recorded when a customer reports it. Nothing in the app measures it."
        ),
        "security_requirements": (
            "Recorded when a customer asks for it. Nothing in the app measures it."
        ),
        "cloud_run_requests": "No reading has been taken yet.",
    }
    for key, reason in reasons.items():
        row = by_id[key]
        assert (row.status, row.current, row.share_percent, row.step, row.reason) == (
            "not_measured",
            None,
            None,
            None,
            reason,
        ), key
    failed = by_id["email_sends"]
    assert (failed.status, failed.current, failed.stale) == ("warning", 42, True)
    assert failed.reason == "Last reading failed. The figure shown is the last good one."
    assert failed.measured_at is not None
    assert by_id["artifact_registry"].stale is True
    assert result.summary.model_dump() == {
        "worst_step": 80,
        "needing_action": 1,
        "measured": 2,
        "not_measured": 7,
    }
    audited = "SELECT count(*) FROM audit_log WHERE action LIKE 'operator%%'"
    assert rows(header_db, audited) == [(0,)]


def test_a_session_from_before_mfa_was_enrolled_must_verify_first(header_db, monkeypatch):
    """E18-S13 P2: login stamps a session verified when no factor exists; enrolling ends that."""
    member(header_db, "plain@example.test")
    monkeypatch.setenv("OPERATOR_EMAILS", "plain@example.test")

    async def scenario():
        async with client(app) as old, client(app) as new:
            await login(old, email="plain@example.test", enroll=False)
            await login(new, email="plain@example.test", enroll=False)
            enrollment = await new.post(
                "/api/v1/auth/mfa/enroll",
                headers=headers(new, "enroll"),
                json={"password": "disposable bootstrap test passphrase"},
            )
            confirmed = await new.post(
                "/api/v1/auth/mfa/confirm",
                headers=headers(new, "confirm"),
                json={"code": pyotp.TOTP(enrollment.json()["secret"]).now()},
            )
            assert confirmed.status_code == 204, confirmed.text
            assert (await new.get(URL)).status_code == 200
            refused = await old.get(URL)
            assert refused.status_code in (403, 404), refused.text
            blocked = await old.get("/api/v1/org/units")
            assert blocked.status_code == 403
            assert blocked.headers["www-authenticate"] == "mfa"

    asyncio.run(scenario())


def test_the_customer_trigger_counts_as_needing_action(header_db, monkeypatch):
    """E18-S13 P11: nothing else measured, ten paying customers."""
    monkeypatch.setenv("OPERATOR_EMAILS", ADMIN)
    monkeypatch.setattr("flo.modules.ops.graduation.paying_customers", lambda connection: 10)
    summary = get().json()["summary"]
    assert (summary["worst_step"], summary["needing_action"]) == (100, 1)
