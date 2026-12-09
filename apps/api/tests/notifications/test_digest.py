"""One digest per person per UTC day, and the daily cap that digests may not eat (E17-S03)."""

import asyncio
import logging
from contextlib import contextmanager
from datetime import date
from uuid import uuid4

import psycopg
import pytest

from flo.api import internal
from flo.api.health import app
from flo.kernel.config import Settings
from flo.kernel.logging import correlation_context
from flo.kernel.outbox import OutboxDispatcher
from flo.kernel.outbox.store import OutboxStore, WorkerOutboxStore, email_sends_24h
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.identity.service import IdentityAuthorizationService
from flo.modules.notifications import digest, service
from tests.authz.conftest import ROOT, load_migration
from tests.isolation.test_real_sessions import client, headers
from tests.notifications.conftest import member, rows, tx
from tests.org.test_bootstrap import connection_url

DAY = date(2026, 12, 3)
LINK = "/requisitions/00000000-0000-0000-0000-000000000001"


@pytest.fixture(autouse=True)
def empty_outbox(header_db):
    header_db[0].execute("DELETE FROM outbox")


def notify(db, user, key=None, *, event="approval.outcome", context=None, org=None):
    with tx(db, org) as scope:
        service.notify(
            db[0],
            scope,
            event=event,
            recipients=[user],
            link=LINK,
            reference="REQ-00001",
            context=context or {},
            idempotency_key=key or uuid4().hex,
        )


def run(db, today=DAY, org=None):
    return digest.run_org(db[0], Scope(org or db[1]), today=today)


def digests(db):
    return (
        db[0]
        .execute(
            "SELECT priority, payload, idempotency_key FROM outbox "
            "WHERE payload->>'template'='notification-digest-v1' ORDER BY idempotency_key"
        )
        .fetchall()
    )


def pending(db, org=None):
    with tx(db, org):
        return db[0].execute("SELECT count(*) FROM notification WHERE email_pending").fetchone()[0]


# --- notify() -------------------------------------------------------------------------------


def test_notify_holds_unlocked_email_sends_locked_at_once_and_neither_when_off(header_db):
    user = member(header_db, "a@example.test")
    notify(header_db, user, "held")
    assert rows(header_db, "SELECT email, email_pending FROM notification") == [(False, True)]
    assert header_db[0].execute("SELECT count(*) FROM outbox").fetchone() == (0,)

    notify(header_db, user, "locked", event="security.password_reset")
    assert rows(
        header_db,
        "SELECT email, email_pending FROM notification WHERE idempotency_key='locked'",
    ) == [(True, False)]
    assert header_db[0].execute("SELECT priority, idempotency_key FROM outbox").fetchall() == [
        (0, f"locked:{user}")
    ]

    with tx(header_db) as scope:
        service.set_preference(
            header_db[0], scope, user, "approval.outcome", in_app=True, email=False
        )
    notify(header_db, user, "off")
    assert rows(
        header_db, "SELECT email, email_pending FROM notification WHERE idempotency_key='off'"
    ) == [(False, False)]
    assert header_db[0].execute("SELECT count(*) FROM outbox").fetchone() == (1,)


# --- digest ---------------------------------------------------------------------------------


def test_one_digest_per_recipient_marks_every_row(header_db):
    a, b = member(header_db, "a@example.test"), member(header_db, "b@example.test")
    for user in (a, a, a, b):
        notify(header_db, user)
    assert run(header_db) == 2
    sent = digests(header_db)
    assert [row[0] for row in sent] == [1, 1]
    assert sorted(row[1]["to"] for row in sent) == ["a@example.test", "b@example.test"]
    assert (
        rows(
            header_db,
            "SELECT email_pending, email, digested_at IS NOT NULL FROM notification",
        )
        == [(False, True, True)] * 4
    )


def test_a_second_run_the_same_day_sends_nothing_and_later_rows_wait_for_tomorrow(header_db):
    user = member(header_db, "a@example.test")
    notify(header_db, user)
    assert run(header_db) == 1
    assert run(header_db) == 0
    notify(header_db, user)
    assert run(header_db) == 0
    assert len(digests(header_db)) == 1 and pending(header_db) == 1
    assert run(header_db, date(2026, 12, 4)) == 1
    assert len(digests(header_db)) == 2 and pending(header_db) == 0


def test_email_turned_off_or_deactivated_before_the_digest_is_cleared_unsent(header_db):
    off, gone = member(header_db, "off@example.test"), member(header_db, "gone@example.test")
    notify(header_db, off)
    notify(header_db, gone)
    with tx(header_db) as scope:
        service.set_preference(
            header_db[0], scope, off, "approval.outcome", in_app=True, email=False
        )
    with correlation_context("deactivate"):
        identity = IdentityAuthorizationService(header_db[0], Scope(header_db[1]), header_db[3])
        assert identity.deactivate_user(gone)
    assert run(header_db) == 0
    assert digests(header_db) == [] and pending(header_db) == 0
    assert rows(header_db, "SELECT email, digested_at FROM notification") == [(False, None)] * 2


def test_items_are_the_newest_twenty_with_three_keys_and_no_context(header_db):
    user = member(header_db, "a@example.test")
    for n in range(25):
        notify(header_db, user, f"k{n}", context={"number": "secret-comment"})
        with tx(header_db):
            header_db[0].execute(
                "UPDATE notification SET reference=%s, created_at=now() + %s * interval '1 s' "
                "WHERE idempotency_key=%s",
                (f"R{n}", n, f"k{n}"),
            )
    assert run(header_db) == 1
    [(_, payload, _)] = digests(header_db)
    context = payload["context"]
    assert [item["reference"] for item in context["items"]] == [f"R{n}" for n in range(24, 4, -1)]
    assert context["more"] == 5 and context["home_link"] == "https://xlr8flo.summello.com/"
    assert {i["link"] for i in context["items"]} == {"https://xlr8flo.summello.com" + LINK}
    assert payload["subject"] == "Your XLR8 FLO notifications"
    assert all(set(item) == {"title", "reference", "link"} for item in context["items"])
    assert context["items"][0]["title"] == "Approval Decided"
    assert "secret-comment" not in str(payload)
    assert pending(header_db) == 0


def test_a_digest_for_one_organization_never_touches_another(header_db):
    mine = member(header_db, "a@example.test")
    other_org = header_db[2]
    theirs = member(header_db, "b@example.test", org=other_org)
    notify(header_db, mine)
    notify(header_db, theirs, org=other_org)
    assert run(header_db) == 1
    assert pending(header_db, other_org) == 1
    assert [row[1]["to"] for row in digests(header_db)] == ["a@example.test"]


# --- daily cap ------------------------------------------------------------------------------


@contextmanager
def writing(db):
    scope = Scope(db[1])
    with correlation_context("cap"), tenant_transaction(db[0], scope):
        yield OutboxStore(db[0], scope)


def sent_rows(db, count, hours=1):
    for _ in range(count):
        db[0].execute(
            "INSERT INTO outbox (id, org_id, topic, payload, idempotency_key, state, "
            "provider_message_id, sent_at, correlation_id) "
            "VALUES (%s, %s, 'email', '{}', %s, 'sent', 'm', now() - %s * interval '1 hour', 'c')",
            (uuid4(), db[1], uuid4().hex, hours),
        )


def queue(db):
    with writing(db) as store:
        # digest first and older: only the priority ordering puts the transactional one ahead
        store.add_email(
            to="d@example.test", template="t", context={}, idempotency_key="d", priority="digest"
        )
        store.add_email(to="t@example.test", template="t", context={}, idempotency_key="t")
        store.add("webhook", {}, idempotency_key="w")


def claim_all(db, cap=10, reserve=3):
    claimed = []
    while True:
        with db[0].transaction():
            row = WorkerOutboxStore(db[0]).claim(cap, reserve)
        if row is None:
            return claimed
        claimed.append(row.idempotency_key)


@pytest.mark.parametrize(
    ("already", "emails"),
    [(4, ["t", "d"]), (7, ["t"]), (10, [])],
)
def test_claim_bands(header_db, already, emails):
    # a claimed row counts too, so 4 sent leaves room for both below the reserve line of 7
    sent_rows(header_db, already)
    sent_rows(header_db, 5, hours=25)  # outside the window
    queue(header_db)
    got = claim_all(header_db)
    assert [key for key in got if key != "w"] == emails
    assert "w" in got
    if not emails:
        assert (
            header_db[0]
            .execute(
                "SELECT state, attempts, last_error FROM outbox WHERE idempotency_key IN ('t','d')"
            )
            .fetchall()
            == [("pending", 0, None)] * 2
        )


def test_with_six_sent_both_emails_are_eligible_transactional_first(header_db):
    sent_rows(header_db, 6)
    queue(header_db)
    header_db[0].execute("DELETE FROM outbox WHERE idempotency_key='w'")
    with header_db[0].transaction():
        assert WorkerOutboxStore(header_db[0]).claim(10, 3).idempotency_key == "t"
    # the claimed row now counts as the seventh send, so the digest waits
    assert claim_all(header_db) == []
    header_db[0].execute("DELETE FROM outbox WHERE idempotency_key='t'")
    assert claim_all(header_db) == ["d"]


def test_two_concurrent_claimers_spend_the_last_send_once(header_db):
    sent_rows(header_db, 9)
    with writing(header_db) as store:
        for key in ("a", "b"):
            store.add_email(to="a@example.test", template="t", context={}, idempotency_key=key)
    url = connection_url(header_db[0])
    with psycopg.connect(url) as first, psycopg.connect(url) as second:

        async def race():
            got = WorkerOutboxStore(first).claim(10, 3)
            assert got is not None  # transaction still open: the cap lock is held
            other = asyncio.create_task(asyncio.to_thread(WorkerOutboxStore(second).claim, 10, 3))
            await asyncio.sleep(0.5)
            first.commit()
            return await other

        assert asyncio.run(race()) is None
        second.commit()


def test_email_sends_24h_matches_the_monitor_and_the_quota_uses_the_setting(header_db):
    sent_rows(header_db, 3)
    sent_rows(header_db, 2, hours=25)
    settings = Settings(database_url=connection_url(header_db[0]), email_daily_cap=50)
    with header_db[0].transaction():
        header_db[0].execute("SET LOCAL app.org_id = '00000000-0000-0000-0000-000000000000'")
        header_db[0].execute("SET LOCAL app.worker = 'jobs'")
        assert email_sends_24h(header_db[0]) == 3
    assert asyncio.run(internal._email_sends_24h(settings)) == 3
    from tests.test_internal import _collectors

    values = dict.fromkeys(internal.QUOTA_POLICIES, 1) | {"email_sends": 40}
    report = asyncio.run(internal.quota_health(_collectors(values), settings))
    assert report.metrics["email_sends"].limit == 50
    assert [a.metric for a in report.alerts] == ["email_sends"]


@pytest.mark.parametrize(("cap", "reserve"), [(100, 100), (100, 101), (100, -1)])
def test_settings_refuse_a_reserve_outside_the_cap(cap, reserve):
    with pytest.raises(ValueError, match="reserve"):
        Settings(email_daily_cap=cap, email_transactional_reserve=reserve)


def test_a_tick_that_holds_email_logs_it_once(header_db, caplog):
    sent_rows(header_db, 10)
    with writing(header_db) as store:
        for key in ("a", "b"):
            store.add_email(to="a@example.test", template="t", context={}, idempotency_key=key)
        store.add("webhook", {}, idempotency_key="w1")
        store.add("webhook", {}, idempotency_key="w2")
    dispatcher = OutboxDispatcher(
        header_db[0],
        {"email": lambda row: "m", "webhook": lambda row: "m"},
        random_fraction=lambda: 0,
        email_daily_cap=10,
        email_transactional_reserve=3,
    )
    with caplog.at_level(logging.ERROR):
        assert dispatcher.run().sent == 2
    [record] = [
        r for r in caplog.records if getattr(r, "business_monitor", None) == "email_cap_reached"
    ]
    assert (record.sent, record.cap, record.reserve, record.held) == (10, 10, 3, 2)


# --- migration, job and route ----------------------------------------------------------------


def test_down_then_up_keeps_outbox_and_notification_rows(header_db):
    migration = load_migration(ROOT / "migrations/20261203_0100_email_digest.py", "digest-mig")
    user = member(header_db, "a@example.test")
    notify(header_db, user)
    with writing(header_db) as store:
        store.add_email(
            to="a@example.test", template="t", context={}, idempotency_key="k", priority="digest"
        )
    keep_outbox = "SELECT to_jsonb(o) - 'priority' FROM outbox o"
    keep_note = "SELECT to_jsonb(n) - 'email_pending' - 'digested_at' FROM notification n"
    before = header_db[0].execute(keep_outbox).fetchall(), rows(header_db, keep_note)
    migration.downgrade(header_db[0])
    assert (header_db[0].execute(keep_outbox).fetchall(), rows(header_db, keep_note)) == before
    migration.upgrade(header_db[0])
    assert (header_db[0].execute(keep_outbox).fetchall(), rows(header_db, keep_note)) == before
    with pytest.raises(psycopg.errors.CheckViolation):
        header_db[0].execute("UPDATE outbox SET priority=2")


def test_the_jobs_tick_runs_a_queued_digest(header_db, monkeypatch):
    from flo.api import document_types
    from flo.kernel.outbox.dispatcher import OutboxSummary

    user = member(header_db, "a@example.test")
    notify(header_db, user)
    assert digest.enqueue_all(header_db[0]) == 2
    monkeypatch.setattr(document_types, "register_document_types", lambda: None)
    monkeypatch.setattr(internal, "create_email_sender", lambda settings: object())
    monkeypatch.setattr(internal.OutboxDispatcher, "run", lambda self, budget: OutboxSummary())
    report = internal._run_jobs_tick(Settings())
    # Two jobs under test plus one first ledger-summary refresh per organization (E15-S02).
    assert report.jobs.done == 4 and report.jobs.dead == 0
    assert len(digests(header_db)) == 1


def test_internal_digest_trigger_origin_key_and_nonreplay(header_db, monkeypatch):
    from flo.api.origin_auth import require_origin_secret

    app.dependency_overrides.pop(require_origin_secret)
    token = "A" * 32
    monkeypatch.setenv("ORIGIN_SHARED_SECRET", token)

    async def scenario():
        async with client(app) as browser:
            await browser.get("/api/v1/auth/sessions", headers={"X-FLO-Origin-Secret": token})
            path = "/internal/jobs/notification-digest"
            for secret in (None, "incorrect"):
                h = headers(browser, uuid4().hex)
                if secret:
                    h["X-FLO-Origin-Secret"] = secret
                assert (await browser.post(path, headers=h)).status_code == 404
            h = headers(browser) | {"X-FLO-Origin-Secret": token}
            h.pop("Idempotency-Key")
            assert (await browser.post(path, headers=h)).status_code == 400
            assert header_db[0].execute("SELECT count(*) FROM job").fetchone() == (0,)
            for key in (uuid4().hex, uuid4().hex):
                response = await browser.post(
                    path, headers=headers(browser, key) | {"X-FLO-Origin-Secret": token}
                )
                assert response.status_code == 200, response.text
                assert response.json() == {"organizations": 2}
            assert header_db[0].execute(
                "SELECT count(*) FROM job WHERE kind='notification-digest'"
            ).fetchone() == (4,)
            assert header_db[0].execute("SELECT count(*) FROM outbox").fetchone() == (0,)

    asyncio.run(scenario())
