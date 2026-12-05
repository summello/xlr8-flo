"""One notification email per person per UTC day, so notices never starve transactional mail."""

import logging
from collections.abc import Callable
from datetime import UTC, date, datetime
from itertools import groupby
from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.jobs import Job, JobQueue
from flo.kernel.jobs.queue import JobConnection
from flo.kernel.logging import correlation_context
from flo.kernel.outbox.store import OutboxConnection, OutboxStore
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    active_user_ids,
    emails_by_id,
)
from flo.modules.notifications.catalogue import BY_NAME, LINK_TARGETS
from flo.modules.notifications.models import NotificationRepository
from flo.modules.notifications.service import channels_for, email_link

Connection = psycopg.Connection[tuple[object, ...]]
JOB_KIND = "notification-digest"
MAX_ITEMS = 20
_logger = logging.getLogger(__name__)
SUBJECT = "Your XLR8 FLO notifications"


def _item_link(path: str) -> str:
    # A stored link that is no longer a target must not fail the whole organization's digest.
    return email_link(path if any(p.fullmatch(path) for p, _ in LINK_TARGETS) else "/")


def run_org(conn: Connection, scope: Scope, *, today: date | None = None) -> int:
    """Queue today's digests for one organization; returns how many."""
    today = today or datetime.now(UTC).date()
    digests = 0
    with correlation_context(JOB_KIND), tenant_transaction(cast(RlsSession, conn), scope):
        repo = NotificationRepository(conn, scope)
        rows = repo.execute(
            "SELECT recipient_id,id,event,reference,link FROM notification "
            "WHERE org_id=%(org_id)s AND email_pending "
            "ORDER BY recipient_id,created_at DESC,id DESC FOR UPDATE SKIP LOCKED"
        ).fetchall()
        identities = cast(IdentityAuthorizationConnection, conn)
        recipients = list({cast(UUID, row[0]) for row in rows})
        active = active_user_ids(identities, scope, recipients)
        emails = emails_by_id(identities, list(active))
        outbox = OutboxStore(cast(OutboxConnection, conn), scope)
        for key_column, group in groupby(rows, key=lambda row: row[0]):
            user = cast(UUID, key_column)
            wanted: list[tuple[object, ...]] = []
            dropped: list[tuple[object, ...]] = []
            for row in group:
                on = user in active and channels_for(conn, scope, user, cast(str, row[2])).email
                (wanted if on else dropped).append(row)
            if dropped:
                repo.execute(
                    "UPDATE notification SET email_pending=false "
                    "WHERE org_id=%(org_id)s AND id=ANY(%(ids)s)",
                    {"ids": [row[1] for row in dropped]},
                )
            address = emails.get(user)
            if not wanted or address is None:
                continue
            key = f"notification-digest:{user}:{today.isoformat()}"
            if repo.execute(
                "SELECT 1 FROM outbox WHERE org_id=%(org_id)s AND idempotency_key=%(key)s",
                {"key": key},
            ).fetchone():
                continue  # one per day; these rows stay pending for tomorrow's
            # Label, reference and link only: the event's context never enters a digest.
            items = [
                {
                    "title": BY_NAME[cast(str, event)].label,
                    "reference": reference,
                    "link": _item_link(str(link)),
                }
                for _, _, event, reference, link in wanted[:MAX_ITEMS]
            ]
            outbox.add_email(
                to=address,
                template="notification-digest-v1",
                context={
                    "items": items,
                    "more": len(wanted) - len(items),
                    "home_link": email_link("/"),
                },
                subject=SUBJECT,
                idempotency_key=key,
                priority="digest",
            )
            repo.execute(
                "UPDATE notification SET email_pending=false,email=true,digested_at=now() "
                "WHERE org_id=%(org_id)s AND id=ANY(%(ids)s)",
                {"ids": [row[1] for row in wanted]},
            )
            digests += 1
    _logger.info(
        "business_monitor=notification_digests org_id=%s count=%s",
        scope.org_id,
        digests,
        extra={
            "business_monitor": "notification_digests",
            "org_id": str(scope.org_id),
            "count": digests,
        },
    )
    return digests


def enqueue_all(conn: Connection) -> int:
    """Enumerate tenant ids and queue one independent, retryable job per organization."""
    with conn.transaction():
        orgs = conn.execute(
            "SELECT DISTINCT org_id FROM identity_membership ORDER BY org_id"
        ).fetchall()
    for row in orgs:
        scope = Scope(cast(UUID, row[0]))
        with tenant_transaction(cast(RlsSession, conn), scope):
            JobQueue(cast(JobConnection, conn), scope).enqueue(JOB_KIND, {})
    return len(orgs)


def job_handler(connect: Callable[[], Connection]) -> Callable[[Job], None]:
    """Run on an independent connection while the runner owns its queue transaction."""

    def handle(job: Job) -> None:
        with connect() as conn:
            run_org(conn, Scope(job.org_id))

    return handle
