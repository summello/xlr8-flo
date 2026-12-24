"""E19-S06 P8 (operator, 12 Dec 2026): attachment uploads pause at the storage plan limit."""

import asyncio
from uuid import uuid4

import pytest

from flo.api.health import app
from flo.api.imports import get_import_storage
from flo.api.internal import QUOTA_POLICIES
from flo.modules.imports.service import template_file
from tests.collaboration.test_attachments import document, upload
from tests.isolation.test_real_sessions import client, headers, login
from tests.requisitions.test_header import send, unit

COPY = "Uploads are paused: storage is full. Nothing was lost. Ask your administrator."


def measured(db, metric, current, *, error=None, age_minutes=0):
    policy = QUOTA_POLICIES[metric]
    db[0].execute("DELETE FROM platform_quota_state WHERE metric=%s", (metric,))
    db[0].execute(
        "INSERT INTO platform_quota_state (metric, current, trigger_value, limit_value, unit, "
        "measured_at, error, updated_at) "
        "VALUES (%s, %s, %s, %s, %s, now() - %s * interval '1 minute', %s, now())",
        (metric, current, policy.trigger, policy.limit, policy.unit, age_minutes, error),
    )


def count(db, table):
    return db[0].execute(f"SELECT count(*) FROM {table}").fetchone()[0]


@pytest.mark.parametrize("metric", ["r2_storage", "neon_storage"])
def test_at_the_limit_both_upload_routes_answer_503_and_store_nothing(collaboration_db, metric):
    db, store, req, _, _ = collaboration_db

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            first = await upload(browser, document(req) + "/attachments")
            assert first.status_code == 201, first.text
            url = f"/api/v1/attachments/{first.json()['id']}"
            measured(db, metric, QUOTA_POLICIES[metric].limit)
            for target in (document(req) + "/attachments", url + "/versions"):
                refused = await upload(browser, target)
                assert refused.status_code == 503, refused.text
                assert refused.json()["detail"] == COPY
            assert len(store.objects) == 1
            assert (count(db, "attachment"), count(db, "attachment_version")) == (1, 1)
            # reads, deletes and every other write carry on
            assert (await browser.get(url + "/content")).status_code == 200
            gone = await browser.delete(url, headers=headers(browser))
            assert gone.status_code == 204, gone.text
            made = await send(
                browser, "POST", "", {"title": "At the limit", "bu_id": str(unit(db, "Z").id),
                                      "sponsor_ids": [str(db[3])]}
            )  # fmt: skip
            assert made.status_code == 201, made.text

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "reading",
    [
        {"current": "below"},
        {"current": "trigger"},
        None,
        {"current": None},
        {"current": "limit", "error": "collector_failed"},
        {"current": "limit", "age_minutes": 46},
    ],
    ids=["limit-minus-one", "trigger", "no-row", "unmeasured", "error", "stale"],
)
def test_anything_short_of_a_fresh_reading_at_the_limit_uploads(collaboration_db, reading):
    db, store, req, _, _ = collaboration_db
    if reading is not None:
        for metric in ("r2_storage", "neon_storage"):
            policy = QUOTA_POLICIES[metric]
            value = {"below": policy.limit - 1, "trigger": policy.trigger, "limit": policy.limit}
            measured(db, metric, **reading | {"current": value.get(reading["current"])})

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            first = await upload(browser, document(req) + "/attachments")
            assert first.status_code == 201, first.text
            second = await upload(browser, f"/api/v1/attachments/{first.json()['id']}/versions")
            assert second.status_code == 201, second.text

    asyncio.run(scenario())


def test_a_data_import_is_not_refused_by_the_storage_rule(collaboration_db):
    db, store, _, _, _ = collaboration_db
    app.dependency_overrides[get_import_storage] = lambda: store
    for metric in ("r2_storage", "neon_storage"):
        measured(db, metric, QUOTA_POLICIES[metric].limit)
    data, media_type, _ = template_file("projects", "csv")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            return await browser.post(
                "/api/v1/imports",
                data={"template": "projects"},
                files={"file": ("data.csv", data, media_type)},
                headers=headers(browser, uuid4().hex)
                | {"Content-Type": "multipart/form-data; boundary=paused-test"},
            )

    response = asyncio.run(scenario())
    assert response.status_code == 201, response.text
    assert len(store.objects) == 1
