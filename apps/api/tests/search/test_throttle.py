"""SEC-010: search is throttled per identity and organization, before any list runs."""

import asyncio
import logging
from uuid import uuid4

import pytest

from flo.api.health import app
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.modules.projects.service import ProjectService
from flo.modules.search import service
from flo.modules.search.schemas import SearchGrants
from tests.isolation.test_real_sessions import client, login
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401

QUERY = "Quillon-private"


class Clock:
    now = 1000.0

    def __call__(self):
        return self.now


@pytest.fixture
def clock(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(service, "_clock", clock)
    monkeypatch.setattr(service, "_windows", {})
    return clock


def nothing(user):
    none = GrantedScopes(user, False, frozenset(), frozenset())
    return SearchGrants(none, none, none, none, none)


def search(db, user, org):
    return service.SearchService(db[0], Scope(org), user).search(QUERY, 5, nothing(user))


def test_the_61st_request_in_a_window_is_429_and_runs_no_list(
    header_db, clock, monkeypatch, caplog
):
    caplog.set_level(logging.DEBUG)

    async def scenario():
        async with client(app) as browser:
            await login(browser)

            async def get():
                return await browser.get("/api/v1/search", params={"q": QUERY})

            for _ in range(60):
                assert (await get()).status_code == 200

            def boom(*args, **kwargs):
                raise AssertionError("a throttled search queried")

            with monkeypatch.context() as patch:
                patch.setattr(ProjectService, "list", boom)
                clock.now += 20.5
                refused = await get()
                assert refused.status_code == 429, refused.text
                assert refused.json()["checks"]["problem"] == "search_throttled"
                assert refused.headers["retry-after"] == "40"
                assert (await get()).status_code == 429
            clock.now += 39.5  # the window that began at the first request is over
            assert (await get()).status_code == 200

    asyncio.run(scenario())
    assert "search.throttled" in caplog.text
    assert QUERY not in "".join(r.getMessage() for r in caplog.records if r.name.startswith("flo."))


def test_windows_are_per_identity_and_organization(header_db, clock, caplog):
    db = header_db
    one, two = uuid4(), uuid4()
    for _ in range(60):
        search(db, one, db[1])
    with pytest.raises(ProblemError) as error:
        search(db, one, db[1])
    assert error.value.code == ErrorCode.TOO_MANY_REQUESTS
    assert 1 <= int(error.value.headers["Retry-After"]) <= 60
    search(db, two, db[1])  # another identity
    search(db, one, db[2])  # the same identity in another organization
    assert "search.throttled" in caplog.text and QUERY not in caplog.text
