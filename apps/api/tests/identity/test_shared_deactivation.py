"""E18-S13 P1: an administrator ends a shared person's access in their own organization only."""

import asyncio
from uuid import uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.modules.identity.service import AuthorizationTarget, IdentityAuthorizationService
from tests.identity.test_demo_status import PERSON
from tests.identity.test_demo_status import member_of as add_member
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import header_db as header_db


def member_of(conn, *orgs):
    add_member(conn, *orgs)
    return conn.execute("SELECT id FROM identity WHERE email=%s", (PERSON,)).fetchone()[0]


def grant(db, org, person, code):
    auth = IdentityAuthorizationService(db[0], Scope(org), db[3])
    role = auth.seed_baseline_roles()[code]
    auth.grant_role(person, role.id, AuthorizationTarget.organization(org))


def roles(db, person):
    return dict(
        db[0]
        .execute(
            "SELECT org_id, count(*) FROM user_role WHERE user_id=%s GROUP BY org_id", (person,)
        )
        .fetchall()
    )


async def deactivate(browser, person):
    return await browser.post(
        f"/api/v1/admin/users/{person}/deactivate", headers=headers(browser, uuid4().hex)
    )


async def signed_in(browser, org=None):
    await login(browser, PERSON, enroll=False)
    if org:
        chosen = await browser.post(
            "/api/v1/auth/organization",
            json={"org_id": str(org)},
            headers=headers(browser, uuid4().hex),
        )
        assert chosen.status_code == 204, chosen.text


def test_a_shared_person_loses_only_this_organization(header_db):
    db = header_db
    ours, theirs = db[1], db[2]
    person = member_of(db[0], ours, theirs)
    for org in (ours, theirs):
        grant(db, org, person, "requestor")

    async def scenario():
        async with client(app) as admin, client(app) as here, client(app) as there:
            await login(admin)
            await signed_in(here, ours)
            await signed_in(there, theirs)
            assert (await deactivate(admin, person)).status_code == 204
            assert (await here.get("/api/v1/auth/me")).status_code == 401
            assert (await there.get("/api/v1/auth/me")).status_code == 200
            assert (await deactivate(admin, person)).status_code == 404  # no longer theirs to touch
            async with client(app) as again:
                await signed_in(again)
                offered = (await again.get("/api/v1/auth/organizations")).json()
                assert str(theirs) in str(offered) and str(ours) not in str(offered)

    asyncio.run(scenario())
    assert roles(db, person) == {theirs: 1}
    assert db[0].execute(
        "SELECT status, deactivated_at FROM identity WHERE id=%s", (person,)
    ).fetchone() == ("active", None)
    after = db[0].execute(
        "SELECT org_id, after->>'status' FROM audit_log WHERE action='identity.deactivate'"
    )
    assert after.fetchall() == [(ours, "removed")]


def test_the_privileged_count_drops_by_this_organizations_grants_only(header_db):
    db = header_db
    person = member_of(db[0], db[1], db[2])
    for org in (db[1], db[2]):
        grant(db, org, person, "organization-administrator")

    def privileged():
        return (
            db[0]
            .execute("SELECT privileged_role_grants FROM identity WHERE id=%s", (person,))
            .fetchone()[0]
        )

    assert privileged() == 2
    IdentityAuthorizationService(db[0], Scope(db[1]), db[3]).deactivate_user(person)
    assert privileged() == 1 and roles(db, person) == {db[2]: 1}


def test_a_person_of_one_organization_is_deactivated_as_before(header_db):
    db = header_db
    person = member_of(db[0], db[1])
    grant(db, db[1], person, "requestor")

    async def scenario():
        async with client(app) as admin, client(app) as here:
            await login(admin)
            await signed_in(here)
            assert (await deactivate(admin, person)).status_code == 204
            assert (await here.get("/api/v1/auth/me")).status_code == 401

    asyncio.run(scenario())
    assert db[0].execute("SELECT status FROM identity WHERE id=%s", (person,)).fetchone() == (
        "deactivated",
    )
    assert roles(db, person) == {db[1]: 1}  # kept for attribution
