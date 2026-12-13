"""A demo tenant's deliveries: ten emails a UTC day, nothing else (E18-S09 Part B)."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import psycopg

from flo.kernel.identity import IdentityId
from flo.kernel.logging import correlation_context
from flo.kernel.outbox import OutboxDispatcher, OutboxStore, email_handler
from flo.kernel.outbox.store import IdentityOutboxStore
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.org.test_bootstrap import admin_id, connection_url, create
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401

CAP = "demo tenant: daily email cap reached"


class Sender:
    def __init__(self):
        self.sent = []

    def send(self, to, template, context, idempotency_key, **extra):
        self.sent.append(idempotency_key)
        return f"message-{idempotency_key}"


def add(conn, org, count, prefix, topic="email"):
    for n in range(count):
        with correlation_context("test"), tenant_transaction(conn, Scope(org)):
            store = OutboxStore(conn, Scope(org))
            if topic == "email":
                store.add_email(
                    to="x@example.com",
                    template="t",
                    context={},
                    idempotency_key=f"{prefix}-{n}",
                )
            else:
                store.add(topic, {}, idempotency_key=f"{prefix}-{n}")


def dispatcher(conn, sender, handlers=None, **kwargs):
    return OutboxDispatcher(
        conn,
        {"email": email_handler(sender), **(handlers or {})},
        random_fraction=lambda: 0.0,
        **kwargs,
    )


def outcomes(conn, org):
    with tenant_transaction(conn, Scope(org)):
        return conn.execute(
            "SELECT state::text, last_error, count(*) FROM outbox WHERE org_id = %s "
            "GROUP BY 1, 2 ORDER BY 1",
            (org,),
        ).fetchall()


def test_two_workers_send_ten_of_twelve_and_the_count_resets_at_utc_midnight(bootstrap_db):
    conn = bootstrap_db
    demo = create(conn, "DEMO", "d@example.test", is_demo=True).org_id
    real = create(conn, "REAL", "r@example.test").org_id
    add(conn, demo, 12, "demo")
    add(conn, real, 12, "real")
    sender = Sender()

    def work(_):
        with psycopg.connect(connection_url(conn), autocommit=True) as other:
            dispatcher(other, sender).run()

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(work, range(2)))
    assert len([k for k in sender.sent if k.startswith("demo")]) == 10
    assert len([k for k in sender.sent if k.startswith("real")]) == 12
    assert outcomes(conn, demo) == [("dead", CAP, 2), ("sent", None, 10)]
    assert outcomes(conn, real) == [("sent", None, 12)]

    add(conn, demo, 1, "same-day")
    dispatcher(conn, sender).run()
    assert "same-day-0" not in sender.sent

    add(conn, demo, 1, "next-day")
    tomorrow = datetime.now(UTC).replace(hour=0, minute=0, second=1) + timedelta(days=1)
    dispatcher(conn, sender, clock=lambda: tomorrow).run()
    assert "next-day-0" in sender.sent


def test_an_in_flight_row_counts_against_the_cap(bootstrap_db):
    conn = bootstrap_db
    demo = create(conn, "DEMO", "d@example.test", is_demo=True).org_id
    add(conn, demo, 11, "demo")
    # ten claimed and not yet delivered: the eleventh claim must see them
    held = dispatcher(conn, Sender())
    for _ in range(10):
        with conn.transaction():
            assert held._store.claim() is not None
    sender = Sender()
    dispatcher(conn, sender).run()
    assert sender.sent == []
    assert ("dead", CAP, 1) in outcomes(conn, demo)


def test_identity_scoped_mail_is_sent_and_not_counted(bootstrap_db):
    conn = bootstrap_db
    demo = create(conn, "DEMO", "d@example.test", is_demo=True).org_id
    identity = IdentityId(admin_id(conn, "d@example.test"))
    now = datetime.now(UTC)
    with correlation_context("test"), conn.transaction():
        IdentityOutboxStore(conn, identity).add_email(
            to="d@example.test",
            template="t",
            context={},
            idempotency_key="reset-1",
            created_at=now,
            expires_at=now + timedelta(hours=1),
        )
    sender = Sender()
    dispatcher(conn, sender).run()  # first, so it is already sent when the demo rows are counted
    assert sender.sent == ["reset-1"]
    add(conn, demo, 10, "demo")
    dispatcher(conn, sender).run()
    assert len(sender.sent) == 11 and outcomes(conn, demo) == [("sent", None, 10)]


def test_a_non_email_topic_is_suppressed_for_the_demo_tenant_only(bootstrap_db):
    conn = bootstrap_db
    demo = create(conn, "DEMO", "d@example.test", is_demo=True).org_id
    real = create(conn, "REAL", "r@example.test").org_id
    add(conn, demo, 1, f"demo-{uuid4().hex}", "webhook")
    add(conn, real, 1, f"real-{uuid4().hex}", "webhook")
    called = []

    def hook(row):
        called.append(row.org_id)
        return "ok"

    dispatcher(conn, Sender(), {"webhook": hook}).run()
    assert called == [real]
    assert outcomes(conn, demo) == [("dead", "demo tenant: external delivery suppressed", 1)]
