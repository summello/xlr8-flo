"""notify(): one entry point, deduped by key, channels from preferences, caller's transaction."""

from uuid import uuid4

import pytest

from flo.modules.notifications import service
from tests.notifications.conftest import (
    member,
    rows,
    tx,
)

KEY = "approval:one:approved"
LINK = "/requisitions/00000000-0000-0000-0000-000000000001"


def send(db, recipients, *, event="approval.outcome", key=KEY, link=LINK):
    with tx(db) as scope:
        return service.notify(
            db[0],
            scope,
            event=event,
            recipients=recipients,
            link=link,
            reference="REQ-00001",
            context={"number": "REQ-00001"} if event == "approval.outcome" else {},
            idempotency_key=key,
        )


def counts(db):
    return (
        rows(db, "SELECT count(*) FROM notification")[0][0],
        rows(db, "SELECT count(*) FROM outbox WHERE idempotency_key LIKE %s", ("approval:%",))[0][
            0
        ],
    )


def test_notify_twice_with_one_key_writes_one_row_held_for_the_digest(header_db):
    user = member(header_db, "a@example.test")
    assert send(header_db, [user]) == 1
    assert send(header_db, [user]) == 0
    assert counts(header_db) == (1, 0)
    assert rows(header_db, "SELECT in_app,email,email_pending FROM notification") == [
        (True, False, True)
    ]


def test_two_recipients_get_two_rows_and_two_outbox_keys(header_db):
    a, b = member(header_db, "a@example.test"), member(header_db, "b@example.test")
    # a locked event: the only kind that still emails per recipient at once
    assert send(header_db, [b, a, a], event="security.password_reset") == 2
    keys = {r[0] for r in rows(header_db, "SELECT idempotency_key FROM outbox")}
    assert keys == {f"{KEY}:{a}", f"{KEY}:{b}"}


def test_a_recipient_with_no_role_is_told_nothing(header_db):
    ex = member(header_db, "ex@example.test")
    header_db[0].execute("DELETE FROM user_role WHERE user_id=%s", (ex,))
    assert send(header_db, [ex, uuid4()]) == 0
    assert counts(header_db) == (0, 0)


def set_pref(db, user, event, **channels):
    with tx(db) as scope:
        service.set_preference(db[0], scope, user, event, **channels)


def test_email_off_keeps_the_in_app_row_and_sends_nothing(header_db):
    user = member(header_db, "a@example.test")
    set_pref(header_db, user, "approval.outcome", in_app=True, email=False)
    assert send(header_db, [user]) == 1
    assert rows(header_db, "SELECT in_app,email FROM notification") == [(True, False)]
    assert counts(header_db)[1] == 0


def test_both_off_writes_a_suppressed_row_that_the_inbox_hides(header_db):
    user = member(header_db, "a@example.test")
    set_pref(header_db, user, "approval.outcome", in_app=False, email=False)
    assert send(header_db, [user]) == 1
    assert rows(header_db, "SELECT in_app,email FROM notification") == [(False, False)]
    with tx(header_db) as scope:
        page = service.list_notifications(
            header_db[0], scope, user, unread=False, cursor=None, page_size=20
        )
    assert page.items == [] and page.unread_count == 0
    assert counts(header_db)[1] == 0


def test_event_without_a_template_never_emails(header_db):
    user = member(header_db, "a@example.test")
    assert send(header_db, [user], event="project.risk_high", key="risk:1") == 1
    assert rows(header_db, "SELECT in_app,email FROM notification") == [(True, False)]
    assert rows(
        header_db, "SELECT count(*) FROM outbox WHERE idempotency_key LIKE %s", ("risk:%",)
    ) == [(0,)]


@pytest.mark.parametrize("link", ["https://x", "//x", "x"])
def test_bad_link_is_a_value_error_before_any_insert(header_db, link):
    user = member(header_db, "a@example.test")
    with pytest.raises(ValueError):
        send(header_db, [user], link=link)
    assert counts(header_db) == (0, 0)


def test_unknown_event_is_a_value_error(header_db):
    with pytest.raises(ValueError):
        send(header_db, [member(header_db, "a@example.test")], event="nope")


def test_rollback_of_the_callers_transaction_leaves_no_row_and_no_email(header_db):
    user = member(header_db, "a@example.test")
    with pytest.raises(RuntimeError), tx(header_db) as scope:
        service.notify(
            header_db[0],
            scope,
            event="approval.outcome",
            recipients=[user],
            link="/projects",
            reference=None,
            context={},
            idempotency_key=KEY,
        )
        raise RuntimeError("caller fails")
    assert counts(header_db) == (0, 0)


def test_catalogue_email_rules_need_a_template_only_for_locked_events():
    from flo.modules.notifications.catalogue import CATALOGUE
    from flo.modules.notifications.service import _resolve

    for event in CATALOGUE:
        assert not event.locked or event.template is not None
        assert _resolve(event, None).email is ("email" in event.offered)
