"""Per-tenant feature flags (E20-S04, SUP-004), through the production app."""

import asyncio
import importlib.util
import re
from uuid import uuid4

import psycopg
import pytest

from flo.api import auth
from flo.api.assets import router as warehouses_router
from flo.api.fixed_assets import router as assets_router
from flo.api.health import app
from flo.kernel.migrate import apply_migrations, discover_migrations
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.org import features
from tests.assets.test_warehouses import seed
from tests.isolation.test_real_sessions import client, headers, login
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database  # noqa: F401
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401
from tests.org.test_bootstrap import create
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_header import unit

OFF = ["set", "--org-code", "FIRST", "--feature", "assets", "off"]


def overrides(conn, code="FIRST"):
    return conn.execute(
        "SELECT feature_overrides FROM organization_code WHERE code=%s", (code,)
    ).fetchone()[0]


def audits(db):
    with tenant_transaction(db[0], Scope(db[1])):
        return (
            db[0]
            .execute(
                "SELECT before, after FROM audit_log WHERE action='org.feature_changed' ORDER BY id"
            )
            .fetchall()
        )


def test_migration_up_down_up_gives_every_tenant_no_overrides(empty_database):
    path = next(MIGRATIONS.glob("*_feature_overrides.py"))
    spec = importlib.util.spec_from_file_location("feature_overrides_migration", path)
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    revisions = discover_migrations(MIGRATIONS)
    apply_migrations([r for r in revisions if r.revision < migration.revision], empty_database)
    with psycopg.connect(empty_database, autocommit=True) as conn:
        create(conn)
        create(conn, "SECOND", "second@example.test")
        query = "SELECT code, feature_overrides FROM organization_code ORDER BY code"
        for _ in range(2):
            migration.upgrade(conn)
            assert conn.execute(query).fetchall() == [("FIRST", {}), ("SECOND", {})]
            with pytest.raises(psycopg.errors.CheckViolation):
                conn.execute("UPDATE organization_code SET feature_overrides='[]'")
            migration.downgrade(conn)
            assert conn.execute("SELECT count(*) FROM organization_code").fetchone() == (2,)


def test_cli_sets_resets_and_audits_each_change(header_db):
    db = header_db
    conn = db[0]
    assert features.disabled_features(conn, db[1]) == []
    for state, stored in (("off", {"assets": False}), ("on", {"assets": True}), ("default", {})):
        assert features.main([*OFF[:-1], state]) == 0
        assert overrides(conn) == stored
    assert overrides(conn, "SECOND") == {}
    enabled = [(before["enabled"], after["enabled"]) for before, after in audits(db)]
    assert enabled == [(True, False), (False, True), (True, True)]

    assert features.main(["set", "--org-code", "NOPE", "--feature", "assets", "off"]) == 2
    with pytest.raises(SystemExit) as exit_:
        features.main(["set", "--org-code", "FIRST", "--feature", "nope", "off"])
    assert exit_.value.code == 2
    assert overrides(conn) == {}
    assert len(audits(db)) == 3


def test_unknown_stored_keys_and_missing_registry_rows_mean_defaults(header_db):
    conn = header_db[0]
    conn.execute("""UPDATE organization_code SET feature_overrides='{"gone": false}'""")
    assert features.disabled_features(conn, header_db[1]) == []
    assert features.disabled_features(conn, uuid4()) == []


def test_off_hides_every_asset_route_for_that_tenant_only(header_db, monkeypatch):
    db = header_db
    seed(db, unit(db).id, "W1")
    consulted = []
    real = auth.disabled_features

    def spy(connection, org_id):
        consulted.append(org_id)
        return real(connection, org_id)

    monkeypatch.setattr(auth, "disabled_features", spy)
    routes = [
        (method, re.sub(r"\{[^}]*line_no\}", "1", route.path))
        for router in (warehouses_router, assets_router)
        for route in router.routes
        for method in sorted(route.methods)
    ]

    async def me(browser):
        return (await browser.get("/api/v1/auth/me")).json()["organization"]["disabled_features"]

    async def scenario():
        async with client(app) as a, client(app) as b:
            await login(a)
            await login(b, "second@example.test")
            before = (await a.get("/api/v1/warehouses")).json()
            assert [row["code"] for row in before["rows"]] == ["W1"]
            assert await me(a) == []

            assert features.main(OFF) == 0
            assert await me(a) == ["assets"]
            for method, path in routes:
                url = re.sub(r"\{[^}]+\}", str(uuid4()), path)
                consulted.clear()
                response = await a.request(method, url, json={}, headers=headers(a, uuid4().hex))
                assert response.status_code == 404, (method, path, response.text)
                # a missing record is also 404: the flag itself must have been asked
                assert consulted == [db[1]], (method, path)
            assert await me(b) == []
            for path in ("/api/v1/warehouses", "/api/v1/assets"):
                assert (await b.get(path)).status_code == 200

            assert features.main([*OFF[:-1], "on"]) == 0
            assert (await a.get("/api/v1/warehouses")).json() == before

    assert len(routes) > 10
    asyncio.run(scenario())


def test_without_a_session_the_flag_does_not_answer(header_db):
    assert features.main(OFF) == 0

    async def scenario():
        async with client(app) as anonymous:
            assert (await anonymous.get("/api/v1/assets")).status_code == 401

    asyncio.run(scenario())
