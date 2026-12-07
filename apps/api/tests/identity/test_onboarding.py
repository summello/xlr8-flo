"""E17-S08 onboarding tour: profile state, role-shaped steps, isolation, docs gate."""

import asyncio
from pathlib import Path
from uuid import uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.identity.onboarding import TOUR_PERMISSIONS, TOUR_STEPS, tour_steps
from flo.modules.identity.service import is_permission_code
from tests.identity.test_invitations import invites as invites
from tests.identity.test_preferences import _patch, _select
from tests.isolation.test_real_sessions import client, login
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db

TOUR = "/api/v1/me/onboarding-tour"
ALL = [step for step, _ in TOUR_STEPS]
DOCS = Path(__file__).resolve().parents[4] / "docs" / "ops" / "quick-start.md"


def test_tour_steps_unit_order_codes_and_universal_steps():
    assert all(is_permission_code(code) for code in TOUR_PERMISSIONS)
    assert tour_steps(frozenset()) == ["welcome", "terms", "finish"]
    assert tour_steps(frozenset(TOUR_PERMISSIONS)) == ALL
    assert tour_steps(frozenset({"vendor.approve"})) == ["welcome", "terms", "approve", "finish"]


def test_quick_start_document_names_every_step_and_permission():
    text = DOCS.read_text()
    headings = [line for line in text.splitlines() if line.startswith("## ")]
    missing = [step for step in ALL if not any(f"(`{step}`)" in h for h in headings)]
    missing += [code for code in TOUR_PERMISSIONS if f"`{code}`" not in text]
    assert not missing, missing


def test_profile_onboarding_tour_state_roundtrip_audit_and_validation(invites):
    conn, a, _ = invites

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            first = await browser.get("/api/v1/auth/me")
            assert first.json()["onboarding_tour"] == "pending"
            for bad in ("pending", None, "later"):
                assert (await _patch(browser, {"onboarding_tour": bad}, '"1"')).status_code == 422
            assert (
                await _patch(browser, {"onboarding_tour": "completed"}, '"9"')
            ).status_code == 409
            ok = await _patch(browser, {"onboarding_tour": "completed"}, '"1"')
            assert ok.status_code == 200, ok.text
            assert ok.json()["onboarding_tour"] == "completed" and ok.headers["etag"] == '"2"'
            again = await browser.get("/api/v1/auth/me")
            assert again.json()["onboarding_tour"] == "completed"

    asyncio.run(scenario())
    rows = conn.execute(
        "SELECT action, before, after FROM audit_log WHERE target_type='identity' "
        "AND action LIKE 'identity.%%'"
    ).fetchall()
    assert [r[0] for r in rows] == ["identity.profile.set"]
    assert list(rows[0][1]) == ["onboarding_tour"] and list(rows[0][2]) == ["onboarding_tour"]
    assert rows[0][2]["onboarding_tour"] == "completed"


def test_onboarding_tour_steps_follow_grants_and_organization(invites):
    conn, a, b = invites
    me = admin_id(conn)
    conn.execute("INSERT INTO identity_membership(identity_id, org_id) VALUES (%s,%s)", (me, b))

    async def scenario():
        async with client(app) as browser:
            assert (await browser.get(TOUR)).status_code == 401  # no session
            await login(browser)
            assert (await _select(browser, a)).status_code == 204
            assert (await browser.get(TOUR)).json() == {"steps": ALL}  # seeded administrator
            assert (await _select(browser, b)).status_code == 204
            # TEN-010: the same person holds nothing in B, so A's grants never leak
            assert (await browser.get(TOUR)).json() == {"steps": ["welcome", "terms", "finish"]}

    asyncio.run(scenario())


def test_onboarding_tour_offers_a_one_unit_grant_its_step(invites):
    conn, a, _ = invites
    me = admin_id(conn)
    role, unit = uuid4(), uuid4()
    with tenant_transaction(conn, Scope(a)):
        conn.execute("DELETE FROM user_role WHERE user_id=%s", (me,))
        conn.execute(
            "INSERT INTO role(id,org_id,code,name) VALUES (%s,%s,'tour-requester','Requester')",
            (role, a),
        )
        conn.execute(
            "INSERT INTO role_permission(org_id,role_id,permission_code) "
            "VALUES (%s,%s,'requisition.create')",
            (a, role),
        )
        conn.execute(
            "INSERT INTO authorization_scope(org_id,scope_type,scope_id,parent_scope_type,"
            "parent_scope_id) VALUES (%s,'bu',%s,'org',%s)",
            (a, unit, a),
        )
        conn.execute(
            "INSERT INTO user_role(id,org_id,user_id,role_id,scope_type,scope_id) "
            "VALUES (%s,%s,%s,%s,'bu',%s)",
            (uuid4(), a, me, role, unit),
        )

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            assert (await _select(browser, a)).status_code == 204
            assert (await browser.get(TOUR)).json() == {
                "steps": ["welcome", "terms", "request", "finish"]
            }

    asyncio.run(scenario())
