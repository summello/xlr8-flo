"""Daily vendor-document expiry notices through the outbox (VEN-011, OBS-004)."""

import logging
from collections import defaultdict
from collections.abc import Callable
from datetime import date
from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import PermissionHoldersResolver
from flo.kernel.errors import ProblemError
from flo.kernel.jobs import Job, JobQueue
from flo.kernel.jobs.queue import JobConnection
from flo.kernel.logging import correlation_context
from flo.kernel.outbox.store import OutboxConnection, OutboxStore
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.identity.service import (
    AuthorizationConnection,
    AuthorizationResolver,
    AuthorizationTarget,
    IdentityAuthorizationConnection,
    ScopeType,
    emails_by_id,
)
from flo.modules.notifications.service import channels_for, email_link, subject_for
from flo.modules.org.service import today
from flo.modules.vendors.documents import EXPIRING_DAYS, KIND
from flo.modules.vendors.models import VendorRepository
from flo.modules.vendors.service import VendorService

Connection = psycopg.Connection[tuple[object, ...]]
JOB_KIND = "vendor-document-expiry"
ROLE = "vendor-manager"
_logger = logging.getLogger(__name__)


def expired_required_count(conn: Connection, scope: Scope, on: date) -> int:
    """Expired documents of required types: the business-monitor figure (OBS-004)."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = (
            VendorRepository(conn, scope)
            .execute(
                "SELECT count(*) FROM vendor_document d WHERE d.org_id = %(org_id)s "
                "AND d.expiry_date < %(on)s AND EXISTS (SELECT 1 FROM master_record m "
                "WHERE m.org_id = d.org_id AND m.kind = %(kind)s AND m.code = d.type_code "
                "AND m.active AND m.effective_from <= %(on)s "
                "AND (m.effective_to IS NULL OR m.effective_to >= %(on)s) "
                "AND m.attributes @> '{\"required\": true}'::jsonb)",
                {"on": on, "kind": KIND},
            )
            .fetchone()
        )
    return cast(int, row[0]) if row else 0


def _digest_key(scope: Scope, user: UUID, on: date) -> str:
    return f"vendor-doc-digest:{scope.org_id}:{user}:{on.isoformat()}"


def _sent_today(repo: VendorRepository, scope: Scope, user: UUID, on: date) -> bool:
    return (
        repo.execute(
            "SELECT 1 FROM outbox WHERE org_id = %(org_id)s AND idempotency_key = %(key)s",
            {"key": _digest_key(scope, user, on)},
        ).fetchone()
        is not None
    )


def _linked(
    conn: Connection, scope: Scope, user: UUID, item: dict[str, object]
) -> dict[str, object]:
    """The item with its vendor link, only if this recipient may open the vendor page."""
    fields = {k: v for k, v in item.items() if k != "vendor_id"}
    vendor_id = cast(UUID, item["vendor_id"])
    try:
        VendorService(conn, scope, actor_id=user).can_read_request(vendor_id)
    except ProblemError:
        return fields
    return {**fields, "link": email_link(f"/vendors/{vendor_id}")}


def run_org(conn: Connection, scope: Scope, *, on: date | None = None) -> int:
    """Notify each newly expiring or expired document once; returns digests enqueued."""
    on = on or today()
    digests = 0
    with correlation_context(JOB_KIND), tenant_transaction(cast(RlsSession, conn), scope):
        repo = VendorRepository(conn, scope)
        # Serialize runs for this organization so a document is stamped by exactly one.
        repo.execute("SELECT pg_advisory_xact_lock(hashtextextended(%(org_id)s::text, 9))")
        resolver = AuthorizationResolver(cast(AuthorizationConnection, conn), scope)
        rows = repo.execute(
            "SELECT d.id, d.vendor_id, v.number, v.trading_name, v.availability, d.type_code, "
            "d.expiry_date, d.notified_expiring_at IS NOT NULL FROM vendor_document d "
            "JOIN vendor v ON v.org_id = d.org_id AND v.id = d.vendor_id "
            "WHERE d.org_id = %(org_id)s AND d.expiry_date <= %(on)s::date + %(days)s "
            "AND d.notified_expired_at IS NULL ORDER BY d.expiry_date, d.id FOR UPDATE OF d",
            {"on": on, "days": EXPIRING_DAYS},
        ).fetchall()
        holders: dict[UUID, set[UUID]] = {}
        per_user: dict[UUID, list[dict[str, object]]] = defaultdict(list)
        expiring: list[UUID] = []
        expired: list[UUID] = []
        for id, vendor_id, number, name, availability, type_code, expiry, was_expiring in rows:
            is_expired = cast(date, expiry) < on
            if not is_expired and was_expiring:
                continue
            if vendor_id not in holders:
                targets = [cast(TargetProtocol, AuthorizationTarget.organization(scope.org_id))]
                if availability == "restricted":
                    units = repo.execute(
                        "SELECT unit_id FROM vendor_unit WHERE org_id = %(org_id)s "
                        "AND vendor_id = %(id)s",
                        {"id": vendor_id},
                    ).fetchall()
                    targets = [
                        cast(TargetProtocol, AuthorizationTarget(ScopeType.BU, cast(UUID, u[0])))
                        for u in units
                    ]
                holders[cast(UUID, vendor_id)] = {
                    h
                    for t in targets
                    for h in cast(PermissionHoldersResolver, resolver).role_holders(ROLE, t)
                }
            recipients = holders[cast(UUID, vendor_id)]
            if any(_sent_today(repo, scope, u, on) for u in recipients):
                continue  # one digest per recipient per day; left unstamped for tomorrow's
            if not recipients:
                continue  # left unstamped: noticed once a vendor manager exists
            (expired if is_expired else expiring).append(cast(UUID, id))
            item: dict[str, object] = {
                "vendor_id": vendor_id,
                "vendor_number": number,
                "vendor_name": name,
                "type_code": type_code,
                "threshold": "expired" if is_expired else "expiring",
                "expiry_date": cast(date, expiry).isoformat(),
            }
            for user in recipients:
                per_user[user].append(item)
        emails = emails_by_id(cast(IdentityAuthorizationConnection, conn), list(per_user))
        outbox = OutboxStore(cast(OutboxConnection, conn), scope)
        for user, items in per_user.items():
            recipient = emails.get(user)
            if (
                recipient is None
                or not channels_for(conn, scope, user, "vendor_document.expiry").email
            ):
                continue  # opted out: the documents are still stamped notified below
            outbox.add_email(
                to=recipient,
                template="vendor-document-expiry-v1",
                subject=subject_for("vendor_document.expiry"),
                context={"items": [_linked(conn, scope, user, item) for item in items]},
                idempotency_key=_digest_key(scope, user, on),
                priority="digest",
            )
            digests += 1
        if expiring or expired:
            repo.execute(
                "UPDATE vendor_document SET "
                "notified_expiring_at = coalesce(notified_expiring_at, now()), "
                "notified_expired_at = CASE WHEN id = ANY(%(expired)s) THEN now() "
                "ELSE notified_expired_at END WHERE org_id = %(org_id)s AND id = ANY(%(ids)s)",
                {"expired": expired, "ids": expiring + expired},
            )
    count = expired_required_count(conn, scope, on)
    if count:
        _logger.error(
            "business_monitor=expired_vendor_documents org_id=%s count=%s",
            scope.org_id,
            count,
            extra={
                "business_monitor": "expired_vendor_documents",
                "org_id": str(scope.org_id),
                "count": count,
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
