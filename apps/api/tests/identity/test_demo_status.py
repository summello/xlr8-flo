"""`demo` comes from the session's organization, never another one (E18-S09 P2)."""

import asyncio

from flo.api.health import app
from flo.api.origin_auth import require_origin_secret
from flo.kernel.identity import IdentityId, build_local_identity_provider
from flo.modules.identity.service import add_identity_membership
from tests.isolation.test_real_sessions import build_app, client, headers, login
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import connection_url, create, settings

PERSON = "person@example.test"


def member_of(conn, *orgs):
    """A person with no role, so no MFA gate, who belongs to every organization given."""

    async def make():
        provider = await build_local_identity_provider(conn, settings(conn))
        return await provider.create_identity(PERSON, "disposable bootstrap test passphrase")

    identity = IdentityId(asyncio.run(make()))
    for org in orgs:
        add_identity_membership(conn, identity, org)


def use_real_app(conn, monkeypatch):
    """The organization-selection gate is only on the real middleware stack."""
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    monkeypatch.setenv("MFA_ENCRYPTION_KEY", "A" * 43)
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_TIME_COST", "1")
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_MEMORY_COST_KIB", "8192")
    monkeypatch.setenv("FLO_IDENTITY_ARGON2_PARALLELISM", "1")
    monkeypatch.setitem(app.dependency_overrides, require_origin_secret, lambda: None)
    monkeypatch.setattr(app, "middleware_stack", None)


def test_organizations_and_me_report_only_the_session_organizations_flag(bootstrap_db):
    conn = bootstrap_db
    real = create(conn, "REAL", "admin@example.test").org_id
    demo = create(conn, "DEMO", "other@example.test", is_demo=True).org_id
    member_of(conn, real, demo)  # the real tenant is the first membership

    async def scenario():
        async with client(build_app(conn)) as browser:
            await login(browser, PERSON, enroll=False)
            await browser.post(
                "/api/v1/auth/organization",
                json={"org_id": str(real)},
                headers=headers(browser, "pick-real"),
            )
            listed = (await browser.get("/api/v1/auth/organizations")).json()["items"]
            assert {i["org_id"]: i["demo"] for i in listed} == {str(real): False, str(demo): True}
            me = (await browser.get("/api/v1/auth/me")).json()
            assert me["organization"] == {
                "id": str(real),
                "demo": False,
                "disabled_features": [],
                "suspended": None,
                "access_ended": False,
                "administrator": False,
                "trial": None,
            }
            await browser.post(
                "/api/v1/auth/organization",
                json={"org_id": str(demo)},
                headers=headers(browser, "pick-demo"),
            )
            got = await browser.get("/api/v1/auth/me")
            assert got.json()["organization"] == {
                "id": str(demo),
                "demo": True,
                "disabled_features": [],
                "suspended": None,
                "access_ended": False,
                "administrator": False,
                "trial": None,
            }
            patched = await browser.patch(
                "/api/v1/auth/me",
                json={"display_name": "Sales"},
                headers=headers(browser, "rename") | {"If-Match": got.headers["ETag"]},
            )
            assert patched.json()["organization"] == {
                "id": str(demo),
                "demo": True,
                "disabled_features": [],
                "suspended": None,
                "access_ended": False,
                "administrator": False,
                "trial": None,
            }

    asyncio.run(scenario())


def test_without_a_selected_organization_me_is_still_refused_and_shows_nothing(
    bootstrap_db, monkeypatch
):
    conn = bootstrap_db
    use_real_app(conn, monkeypatch)
    real = create(conn, "REAL", "admin@example.test").org_id
    demo = create(conn, "DEMO", "other@example.test", is_demo=True).org_id
    member_of(conn, real, demo)

    async def scenario():
        async with client(app) as browser:
            await login(browser, PERSON, enroll=False)
            refused = await browser.get("/api/v1/auth/me")
            assert refused.status_code == 403, refused.text
            assert refused.json()["type"].endswith("/organization-selection-required")
            assert "demo" not in refused.text

    asyncio.run(scenario())
