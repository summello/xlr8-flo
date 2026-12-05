"""No notification path logs an address, a context value, a reset URL or a token (AUD-006)."""

import logging
from urllib.parse import parse_qs, urlsplit

from flo.kernel.config import Settings
from flo.kernel.identity.reset import PasswordResetService, RequestDevice
from flo.kernel.logging import correlation_context
from flo.kernel.outbox import OutboxDispatcher, email_handler
from flo.kernel.tenancy.context import Scope
from flo.modules.notifications import service
from flo.modules.vendors import expiry
from tests.notifications.conftest import member, tx
from tests.requisitions.test_header import bootstrap_db as bootstrap_db  # noqa: F401
from tests.requisitions.test_header import empty_database as empty_database  # noqa: F401
from tests.requisitions.test_header import header_db as header_db  # noqa: F401
from tests.vendors.test_documents import ON, add, manager, new_vendor, types

ADDRESS = "private.person@example.test"


class Sender:
    def __init__(self):
        self.contexts = []

    def send(self, to, template, context, idempotency_key, attachments=(), subject=None):
        self.contexts.append(context)
        return f"msg-{len(self.contexts)}"


def test_no_notification_path_logs_sensitive_values(header_db, caplog):
    db = header_db
    types(db, TAX=True)
    manager(db)
    add(db, new_vendor(db).id, "TAX", ON)
    user = member(db, ADDRESS)
    db[0].execute("DELETE FROM outbox")
    caplog.set_level(logging.DEBUG)

    secrets = {"number": "REQ-SECRET-77", "batch_id": "batch-secret-88"}
    for event, key, value in [
        ("approval.outcome", "number", secrets["number"]),
        ("import.finished", "batch_id", secrets["batch_id"]),
    ]:
        with tx(db) as scope:
            service.notify(
                db[0],
                scope,
                event=event,
                recipients=[user],
                link="/",
                reference=None,
                context={key: value},
                idempotency_key=event,
            )
    with tx(db) as scope:
        service.notify(
            db[0],
            scope,
            event="security.password_reset",
            recipients=[user],
            link="/",
            reference=None,
            context={"reset_url": "https://x.test/reset?token=url-secret-99"},
            idempotency_key="locked",
        )
    page = service.list_notifications(
        db[0], Scope(db[1]), user, unread=False, cursor=None, page_size=20
    )
    service.mark_read(db[0], Scope(db[1]), user, page.items[0].id)
    expiry.run_org(db[0], Scope(db[1]), on=ON)
    with correlation_context("reset"):
        PasswordResetService(db[0], Settings()).request_reset(
            ADDRESS, RequestDevice("203.0.113.0/24", "Chrome on macOS")
        )
    [(url,)] = (
        db[0]
        .execute(
            "SELECT payload->'context'->>'reset_url' FROM outbox WHERE identity_id IS NOT NULL"
        )
        .fetchall()
    )
    sender = Sender()
    summary = OutboxDispatcher(
        db[0], {"email": email_handler(sender)}, random_fraction=lambda: 0.0
    ).run()
    assert summary.sent == len(sender.contexts) >= 3 and summary.dead == 0

    forbidden = [
        ADDRESS,
        *secrets.values(),
        "url-secret-99",
        url,
        parse_qs(urlsplit(url).query)["token"][0],
    ]
    for record in caplog.records:
        text = record.getMessage() + repr(record.args)
        assert not any(value in text for value in forbidden), record.name
