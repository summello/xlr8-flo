"""TEN-010: global search never returns another tenant's records."""

import asyncio

from flo.api.health import app
from flo.kernel.authz import GrantedScopes
from flo.kernel.tenancy.context import Scope
from flo.modules.search.schemas import SearchGrants
from flo.modules.search.service import SearchService
from tests.isolation.test_real_sessions import client, login
from tests.org.test_bootstrap import admin_id
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db  # noqa: F401
from tests.requisitions.test_lines import lines_db as lines_db  # noqa: F401
from tests.search.world import TRADING, find, ids, search_world  # noqa: F401


def org_a_ids(w):
    own = (w.PA, w.SA, w.PA1, w.PB, w.RA, w.SRA, w.RA1, w.RB, w.QA, w.POA)
    return {str(row.id) for row in own} | {str(w.V[0])}


def queries(w):
    return [w.PA.number, w.RA.number, w.QA.number, w.POA.number, w.V[1], TRADING]


def test_another_tenants_administrator_sees_only_their_own(world):
    w = world

    async def scenario():
        async with client(app) as browser:
            await login(browser, "second@example.test")
            for q in queries(w):
                groups = await find(browser, q, limit=10)
                assert not {h["id"] for g in groups.values() for h in g["hits"]} & org_a_ids(w), q
            for type_, row in (
                ("project", w.foreign_project),
                ("requisition", w.foreign_requisition),
            ):
                assert str(row.id) in ids(await find(browser, row.number, limit=10), type_)

    asyncio.run(scenario())


def test_forged_organization_wide_grants_stay_inside_the_scope(world):
    w = world
    other = admin_id(w.db[0], "second@example.test")
    every = GrantedScopes(other, True, frozenset(), frozenset())
    service = SearchService(w.db[0], Scope(w.db[2]), other)
    for q in queries(w):
        result = service.search(q, 10, SearchGrants(every, every, every, every, every))
        assert not {str(h.id) for g in result.groups for h in g.hits} & org_a_ids(w), q
