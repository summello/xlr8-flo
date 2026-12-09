"""One notification entry point (`notify`), per-event channels, and the caller's own inbox."""

import base64
import json
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.email import APP_ORIGIN
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.outbox.store import OutboxConnection, OutboxStore
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    emails_by_id,
    user_exists,
)
from flo.modules.notifications.catalogue import BY_NAME, CATALOGUE, LINK_TARGETS, Event
from flo.modules.notifications.models import NotificationRepository
from flo.modules.notifications.schemas import (
    MarkedRead,
    NotificationPage,
    NotificationRead,
    PreferenceList,
    PreferenceRead,
)

__all__ = [
    "Channels",
    "channels_for",
    "email_link",
    "list_notifications",
    "list_preferences",
    "mark_all_read",
    "mark_read",
    "notify",
    "set_preference",
    "subject_for",
]

type Conn = psycopg.Connection[tuple[object, ...]]


@dataclass(frozen=True)
class Channels:
    in_app: bool
    email: bool


def _event(name: str) -> Event:
    try:
        return BY_NAME[name]
    except KeyError:
        raise ValueError(f"unknown notification event: {name}") from None


def _require_target(path: str) -> None:
    # fullmatch, not match: `$` alone would let a trailing newline through
    if not any(pattern.fullmatch(path) for pattern, _ in LINK_TARGETS):
        raise ValueError("notification link must be one of LINK_TARGETS")


def email_link(path: str) -> str:
    """The absolute form of an in-app notification link, for an email body."""
    _require_target(path)
    return APP_ORIGIN + path


def subject_for(event: str) -> str:
    """Code-owned subject: a fixed label, never a caller value (XFN-007)."""
    return f"XLR8 FLO: {_event(event).label}"


def _resolve(event: Event, stored: tuple[bool, bool] | None) -> Channels:
    in_app, email = stored if stored is not None else (True, True)
    return Channels(
        in_app=in_app and "in_app" in event.offered,
        email=email
        and "email" in event.offered
        and (event.template is not None or not event.locked),
    )


def channels_for(conn: Conn, scope: Scope, user_id: UUID, event: str) -> Channels:
    """Preference row, else the catalogue default, intersected with what the event offers."""
    definition = _event(event)
    row = (
        NotificationRepository(conn, scope)
        .execute(
            "SELECT in_app,email FROM notification_preference "
            "WHERE org_id=%(org_id)s AND user_id=%(user)s AND event=%(event)s",
            {"user": user_id, "event": event},
        )
        .fetchone()
    )
    return _resolve(definition, None if row is None else (bool(row[0]), bool(row[1])))


def notify(
    conn: Conn,
    scope: Scope,
    *,
    event: str,
    recipients: Iterable[UUID],
    link: str,
    reference: str | None,
    context: Mapping[str, object],
    idempotency_key: str,
    link_allowed: Callable[[UUID], bool] | None = None,
) -> int:
    """Runs on the caller's connection inside the caller's transaction; never opens one.

    `link_allowed` answers, per recipient, what the linked page's guard would; a refused
    recipient is linked to the app home instead."""
    definition = _event(event)
    _require_target(link)
    if not context.keys() <= definition.context_keys:
        raise ValueError(f"notification context key not allowed for {event}")
    repo = NotificationRepository(conn, scope)
    inserted = 0
    for recipient in sorted(set(recipients)):
        if not user_exists(cast(IdentityAuthorizationConnection, conn), scope, recipient):
            continue
        channels = channels_for(conn, scope, recipient, event)
        target = link if link_allowed is None or link_allowed(recipient) else "/"
        row = repo.execute(
            "INSERT INTO notification (org_id,id,recipient_id,event,reference,link,"
            "idempotency_key,in_app,email,email_pending) VALUES (%(org_id)s,gen_random_uuid(),"
            "%(r)s,%(event)s,%(ref)s,%(link)s,%(key)s,%(in_app)s,false,%(pending)s) "
            "ON CONFLICT (org_id,recipient_id,idempotency_key) DO NOTHING RETURNING id",
            {
                "r": recipient,
                "event": event,
                "ref": reference,
                "link": target,
                "key": idempotency_key,
                "in_app": channels.in_app,
                # Mandatory notices go now; every other email waits for the daily digest.
                "pending": channels.email and not definition.locked,
            },
        ).fetchone()
        if row is None:
            continue
        inserted += 1
        address = (
            emails_by_id(cast(IdentityAuthorizationConnection, conn), [recipient]).get(recipient)
            if channels.email and definition.locked
            else None
        )
        if address is not None and definition.template is not None:
            OutboxStore(cast(OutboxConnection, conn), scope).add_email(
                to=address,
                template=definition.template,
                context={**context, "link": email_link(target)},
                subject=subject_for(event),
                idempotency_key=f"{idempotency_key}:{recipient}",
            )
            repo.execute(
                "UPDATE notification SET email=true WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": row[0]},
            )
    return inserted


_FIELDS = "id,event,reference,link,created_at,read_at"


def _read(row: tuple[object, ...]) -> NotificationRead:
    event = cast(str, row[1])
    return NotificationRead(
        id=cast(UUID, row[0]),
        event=event,
        title=BY_NAME[event].label if event in BY_NAME else event,
        reference=cast(str | None, row[2]),
        link=cast(str, row[3]),
        created_at=cast(datetime, row[4]),
        read_at=cast(datetime | None, row[5]),
    )


def _bad_cursor() -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail="Invalid cursor. Restart paging.",
        errors=(ProblemFieldError(field="cursor", message="Invalid cursor. Restart paging."),),
    )


def list_notifications(
    conn: Conn, scope: Scope, user_id: UUID, *, unread: bool, cursor: str | None, page_size: int
) -> NotificationPage:
    params: dict[str, object] = {"user": user_id, "limit": page_size + 1}
    after = ""
    if cursor is not None:
        try:
            value = json.loads(base64.urlsafe_b64decode(cursor))
            params.update(time=datetime.fromisoformat(value["t"]), id=UUID(value["i"]))
        except (ValueError, KeyError, TypeError):
            raise _bad_cursor() from None
        after = " AND (created_at,id) < (%(time)s,%(id)s)"
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = NotificationRepository(conn, scope)
        rows = repo.execute(
            f"SELECT {_FIELDS} FROM notification WHERE org_id=%(org_id)s AND recipient_id=%(user)s "
            "AND in_app"
            + (" AND read_at IS NULL" if unread else "")
            + after
            + " ORDER BY created_at DESC,id DESC LIMIT %(limit)s",
            params,
        ).fetchall()
        count = repo.execute(
            "SELECT count(*) FROM notification WHERE org_id=%(org_id)s AND recipient_id=%(user)s "
            "AND in_app AND read_at IS NULL",
            {"user": user_id},
        ).fetchone()
    items = [_read(r) for r in rows[:page_size]]
    next_cursor = None
    if len(rows) > page_size:
        last = items[-1]
        next_cursor = base64.urlsafe_b64encode(
            json.dumps({"t": last.created_at.isoformat(), "i": str(last.id)}).encode()
        ).decode()
    return NotificationPage(
        items=items, next_cursor=next_cursor, unread_count=int(cast(int, count[0])) if count else 0
    )


def mark_read(conn: Conn, scope: Scope, user_id: UUID, id: UUID) -> NotificationRead:
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = NotificationRepository(conn, scope)
        # The recipient and in_app predicates are the authorization: another user's row is a 404.
        row = repo.execute(
            "UPDATE notification SET read_at=COALESCE(read_at,now()) "
            "WHERE org_id=%(org_id)s AND id=%(id)s AND recipient_id=%(user)s AND in_app "
            f"RETURNING {_FIELDS}",
            {"id": id, "user": user_id},
        ).fetchone()
    if row is None:
        raise ProblemError(ErrorCode.NOT_FOUND)
    return _read(row)


def mark_all_read(conn: Conn, scope: Scope, user_id: UUID) -> MarkedRead:
    with tenant_transaction(cast(RlsSession, conn), scope):
        marked = (
            NotificationRepository(conn, scope)
            .execute(
                "UPDATE notification SET read_at=now() WHERE org_id=%(org_id)s "
                "AND recipient_id=%(user)s AND in_app AND read_at IS NULL",
                {"user": user_id},
            )
            .rowcount
        )
    return MarkedRead(marked=marked)


def _preference(event: Event, channels: Channels) -> PreferenceRead:
    return PreferenceRead(
        event=event.name,
        label=event.label,
        category=event.category,
        channels_offered=sorted(event.offered),
        in_app=channels.in_app,
        email=channels.email,
        locked=event.locked,
    )


def list_preferences(conn: Conn, scope: Scope, user_id: UUID) -> PreferenceList:
    with tenant_transaction(cast(RlsSession, conn), scope):
        stored = {
            cast(str, r[0]): (bool(r[1]), bool(r[2]))
            for r in NotificationRepository(conn, scope)
            .execute(
                "SELECT event,in_app,email FROM notification_preference "
                "WHERE org_id=%(org_id)s AND user_id=%(user)s",
                {"user": user_id},
            )
            .fetchall()
        }
    return PreferenceList(
        items=[_preference(e, _resolve(e, stored.get(e.name))) for e in CATALOGUE]
    )


def set_preference(
    conn: Conn, scope: Scope, user_id: UUID, event: str, *, in_app: bool, email: bool
) -> PreferenceRead:
    definition = BY_NAME.get(event)
    if definition is None:
        raise ProblemError(ErrorCode.NOT_FOUND)
    if definition.locked:
        raise ProblemError(
            ErrorCode.VALIDATION_FAILED,
            detail="This notice is mandatory and cannot be turned off.",
            checks={"problem": "mandatory_notice"},
        )
    wanted = {"in_app": in_app, "email": email}
    errors = tuple(
        ProblemFieldError(field=name, message="This event is not offered on that channel.")
        for name, on in wanted.items()
        if on and name not in definition.offered
    )
    if errors:
        raise ProblemError(
            ErrorCode.VALIDATION_FAILED,
            detail="Turn off the channels this event does not offer and retry.",
            checks={"problem": "channel_not_offered"},
            errors=errors,
        )
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = NotificationRepository(conn, scope)
        before = channels_for(conn, scope, user_id, event)
        repo.execute(
            "INSERT INTO notification_preference (org_id,user_id,event,in_app,email) "
            "VALUES (%(org_id)s,%(user)s,%(event)s,%(in_app)s,%(email)s) "
            "ON CONFLICT (org_id,user_id,event) DO UPDATE SET in_app=EXCLUDED.in_app,"
            "email=EXCLUDED.email,updated_at=now()",
            {"user": user_id, "event": event, "in_app": in_app, "email": email},
        )
        after = Channels(in_app=in_app, email=email)
        audit_event(
            cast(AuditConnection, conn),
            scope,
            actor=AuditActor(ActorKind.USER, user_id),
            action="notification.preference.set",
            target_type="notification_preference",
            before={"event": event, "in_app": before.in_app, "email": before.email},
            after={"event": event, "in_app": after.in_app, "email": after.email},
        )
    return _preference(definition, after)
