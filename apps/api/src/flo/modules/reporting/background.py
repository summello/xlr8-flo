"""Background report exports (E15-S09): E15-S08's render on the job queue, one file per request.

Every status change is one statement guarded by the status it leaves, so a cancel racing the
job resolves to exactly one outcome. The requester alone reads, cancels and downloads (D-60, D-62).
"""

import logging
from collections.abc import Callable, Mapping
from datetime import date
from typing import cast
from uuid import UUID, uuid4

import psycopg
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import AuthorizationTarget as TargetProtocol
from flo.kernel.authz import PermissionResolverFactory
from flo.kernel.db.repo import ScopedRepo
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity import IdentityId
from flo.kernel.jobs.queue import Job, JobConnection, JobProgress, JobQueue
from flo.kernel.jobs.runner import PermanentJobError, TransientJobError
from flo.kernel.logging import correlation_context
from flo.kernel.ports.storage import Storage, opaque_storage_key
from flo.kernel.storage import put_pending, settle_pending
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.service import bounds
from flo.modules.identity.service import AuthorizationTarget, ScopeType
from flo.modules.notifications.service import notify
from flo.modules.org.service import OrgService
from flo.modules.projects.service import ProjectService
from flo.modules.reporting.export import (
    MEDIA,
    ExportFile,
    ExportView,
    Format,
    Marks,
    audit_export,
    build_export,
    check_request,
)
from flo.modules.reporting.schemas import KpiScope, ReportExportRead

EXPORT_JOB_KIND = "report-export"
PURGE_JOB_KIND = "report-export-purge"
# ponytail: one single-shot render inside a tick; render in chunks across ticks only if a tenant
# needs more rows than this.
MAX_BACKGROUND_EXPORT_ROWS = 50_000
MAX_OPEN_EXPORTS = 3  # per person, until the edge throttle (SEC-010, E19-S03)

NO_ACCESS = "You no longer have access to this report."
BUILD_FAILED = "The export could not be built. Try again."
TOO_LARGE = (
    "This report has more than 50,000 rows. Export a business unit or a project report instead."
)

Conn = psycopg.Connection[tuple[object, ...]]
Row = dict[str, object]
logger = logging.getLogger(__name__)


class _Exports(ScopedRepo[Row]):
    """Every statement carries the organization; callers hold a tenant transaction."""

    def __init__(self, conn: Conn, scope: Scope) -> None:
        super().__init__(conn, scope)
        self._conn = conn

    def rows(self, query: str, params: Mapping[str, object] | None = None) -> list[Row]:
        with self._conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(query, self.scoped_params(params))
            return cursor.fetchall()

    def one(self, query: str, params: Mapping[str, object] | None = None) -> Row | None:
        found = self.rows(query, params)
        return found[0] if found else None


def _tx(conn: Conn, scope: Scope):  # type: ignore[no-untyped-def]
    return tenant_transaction(cast(RlsSession, conn), scope)


def _target(row: Row) -> KpiScope:
    return KpiScope.model_validate({"kind": row["target_kind"], "id": row["target_id"]})


def _read(row: Row) -> ReportExportRead:
    return ReportExportRead.model_validate({**row, "target": _target(row)})


def _mine(conn: Conn, scope: Scope, requester: UUID, export_id: UUID) -> Row:
    row = _Exports(conn, scope).one(
        "SELECT * FROM report_export "
        "WHERE org_id=%(org_id)s AND id=%(id)s AND requester_id=%(requester)s",
        {"id": export_id, "requester": requester},
    )
    if row is None:
        raise ProblemError(ErrorCode.NOT_FOUND)
    return row


def _audit(conn: Conn, scope: Scope, actor: UUID, action: str, export_id: UUID, after: Row) -> None:
    audit_event(
        cast(AuditConnection, conn),
        scope,
        actor=AuditActor(ActorKind.USER, actor),
        action=action,
        target_type="report_export",
        target_id=export_id,
        after=after,
    )


def request_export(
    conn: Conn,
    scope: Scope,
    requester: UUID,
    target: KpiScope,
    view: ExportView,
    fmt: Format,
    time_zone: str,
    marks: Marks,
) -> ReportExportRead:
    check_request(time_zone, marks)
    if view.period == "range":
        # The sync export's 422, now: the job would only fail later, holding a queue place.
        bounds(conn, scope, view.period, date.today(), view.start, view.end)
    export_id = uuid4()
    with _tx(conn, scope):
        exports = _Exports(conn, scope)
        # Serializes one person's requests, so two cannot both take the last place.
        exports.rows(
            "SELECT pg_advisory_xact_lock(hashtext(%(org_id)s::text || %(requester)s::text))",
            {"requester": requester},
        )
        open_now = exports.rows(
            "SELECT id FROM report_export WHERE org_id=%(org_id)s "
            "AND requester_id=%(requester)s AND status IN ('queued','running')",
            {"requester": requester},
        )
        if len(open_now) >= MAX_OPEN_EXPORTS:
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="You already have 3 exports running. Wait for one to finish or cancel one.",
                checks={"problem": "too_many_exports"},
            )
        job = JobQueue(cast(JobConnection, conn), scope).enqueue(
            EXPORT_JOB_KIND, {"export_id": str(export_id)}, max_attempts=3
        )
        request = {
            "grain": view.grain,
            "period": view.period,
            "from": view.start.isoformat() if view.start else None,
            "to": view.end.isoformat() if view.end else None,
            "time_zone": time_zone,
            "decimal_mark": marks.decimal,
            "group_mark": marks.group,
        }
        row = exports.one(
            "INSERT INTO report_export "
            "(org_id,id,requester_id,job_id,target_kind,target_id,format,request) VALUES "
            "(%(org_id)s,%(id)s,%(requester)s,%(job)s,%(kind)s,%(target)s,%(format)s,%(request)s) "
            "RETURNING *",
            {
                "id": export_id,
                "requester": requester,
                "job": job.id,
                "kind": target.kind,
                "target": target.id,
                "format": fmt,
                "request": Jsonb(request),
            },
        )
        assert row is not None
        _audit(
            conn,
            scope,
            requester,
            "report.export.requested",
            export_id,
            {"format": fmt, "scope": target.kind, "grain": view.grain, "period": view.period},
        )
    return _read(row)


def list_exports(
    conn: Conn, scope: Scope, requester: UUID, limit: int = 20
) -> list[ReportExportRead]:
    with _tx(conn, scope):
        found = _Exports(conn, scope).rows(
            "SELECT * FROM report_export WHERE org_id=%(org_id)s AND requester_id=%(requester)s "
            "ORDER BY created_at DESC, id LIMIT %(limit)s",
            {"requester": requester, "limit": limit},
        )
    return [_read(row) for row in found]


def get_export(conn: Conn, scope: Scope, requester: UUID, export_id: UUID) -> ReportExportRead:
    with _tx(conn, scope):
        return _read(_mine(conn, scope, requester, export_id))


def cancel_export(conn: Conn, scope: Scope, requester: UUID, export_id: UUID) -> ReportExportRead:
    with _tx(conn, scope):
        exports = _Exports(conn, scope)
        _mine(conn, scope, requester, export_id)
        key = {"id": export_id}
        row = exports.one(
            "UPDATE report_export SET status='cancelled', finished_at=now() "
            "WHERE org_id=%(org_id)s AND id=%(id)s AND status='queued' RETURNING *",
            key,
        ) or exports.one(
            "UPDATE report_export SET cancel_requested=true "
            "WHERE org_id=%(org_id)s AND id=%(id)s AND status='running' RETURNING *",
            key,
        )
        if row is None:
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="This export has already finished and cannot be cancelled.",
                checks={"problem": "export_not_cancellable"},
            )
        _audit(conn, scope, requester, "report.export.cancel", export_id, {"status": row["status"]})
    return _read(row)


def open_export(
    conn: Conn,
    scope: Scope,
    requester: UUID,
    export_id: UUID,
    *,
    can_view: Callable[[KpiScope], bool],
    storage: Storage,
) -> ExportFile:
    """The stored file, only for its requester while they may still view the report (D-60)."""
    # The guards' reads are finished; the audit row must commit on its own.
    if conn.info.transaction_status != TransactionStatus.IDLE:
        conn.commit()
    with _tx(conn, scope):
        row = _mine(conn, scope, requester, export_id)
    target = _target(row)
    if row["status"] != "done" or not can_view(target):
        raise ProblemError(ErrorCode.NOT_FOUND)
    request = cast(Row, row["request"])
    fmt = cast(Format, row["format"])
    window = cast(list[str], request["window"])
    content = storage.get(cast(str, row["storage_key"]))
    with _tx(conn, scope):
        audit_export(
            conn,
            scope,
            requester,
            target,
            fmt,
            _view(request),
            (window[0], window[1]),
            cast(int, row["rows"]),
            {"export_id": str(export_id)},
        )
    return ExportFile(content, MEDIA[fmt], cast(str, row["file_name"]), (window[0], window[1]))


def _view(request: Row) -> ExportView:
    start, end = (
        date.fromisoformat(cast(str, request[k])) if request[k] else None for k in ("from", "to")
    )
    return ExportView(request["grain"], request["period"], start, end)  # type: ignore[arg-type]


def _authorization_target(conn: Conn, scope: Scope, target: KpiScope) -> AuthorizationTarget:
    """The same target the report routes authorize against."""
    if target.id is None:
        return AuthorizationTarget.organization(scope.org_id)
    if target.kind == "unit":
        return AuthorizationTarget(ScopeType.BU, OrgService(conn, scope).get_unit(target.id).id)
    project = ProjectService(conn, scope).get(target.id)
    return AuthorizationTarget(ScopeType.PROJECT, project.id, "project", project.id)


def _notify(conn: Conn, scope: Scope, row: Row, outcome: str) -> None:
    export_id = row["id"]
    notify(
        conn,
        scope,
        event=f"report.export.{outcome}",
        recipients=[cast(UUID, row["requester_id"])],
        link="/reporting/exports",
        reference=None,
        context={"export_id": str(export_id), "format": row["format"]},
        idempotency_key=f"report-export:{export_id}:{outcome}",
    )


def _cancelled(conn: Conn, scope: Scope, export_id: UUID) -> bool:
    """Checkpoint: honour a requested cancellation."""
    with _tx(conn, scope):
        return bool(
            _Exports(conn, scope).rows(
                "UPDATE report_export SET status='cancelled', finished_at=now() "
                "WHERE org_id=%(org_id)s AND id=%(id)s AND status='running' "
                "AND cancel_requested RETURNING id",
                {"id": export_id},
            )
        )


def _fail(conn: Conn, scope: Scope, export_id: UUID, error: str) -> None:
    with _tx(conn, scope):
        # A cancel already asked for wins over the failure: no notice then.
        row = _Exports(conn, scope).one(
            "UPDATE report_export SET finished_at=now(), "
            "status=CASE WHEN cancel_requested THEN 'cancelled' ELSE 'failed' END, "
            "error=CASE WHEN cancel_requested THEN NULL ELSE %(error)s END "
            "WHERE org_id=%(org_id)s AND id=%(id)s AND status IN ('queued','running') RETURNING *",
            {"id": export_id, "error": error},
        )
    if row is None or row["status"] != "failed":
        return
    # Its own transaction: a notice that cannot be written never takes the 'failed' state with it.
    # ponytail: a lost notice is only logged (the exports page shows the failure); queue it as its
    # own job if the monitor ever fires.
    try:
        with _tx(conn, scope):
            _notify(conn, scope, row, "failed")
    except Exception as notice:
        _monitor("report_export_notice_failed", scope, export_id, notice)


def _monitor(name: str, scope: Scope, export_id: UUID, error: Exception) -> None:
    fields = {
        "business_monitor": name,
        "org_id": str(scope.org_id),
        "export_id": str(export_id),
        "error": type(error).__name__,
    }
    logger.error(
        "business_monitor=%(business_monitor)s org_id=%(org_id)s export_id=%(export_id)s "
        "error=%(error)s runbook=docs/ops/reporting-summaries.md",
        fields,
        extra=fields,
    )


def _progress(conn: Conn, scope: Scope, job: Job, export_id: UUID, step: int, text: str) -> None:
    progress = JobProgress(step, 3, text)
    with _tx(conn, scope):
        JobQueue(cast(JobConnection, conn), scope).update_progress(job.id, progress)
        _Exports(conn, scope).rows(
            "UPDATE report_export SET progress=%(progress)s "
            "WHERE org_id=%(org_id)s AND id=%(id)s RETURNING id",
            {"id": export_id, "progress": Jsonb(progress.as_json())},
        )


def _run(
    conn: Conn,
    scope: Scope,
    job: Job,
    export_id: UUID,
    resolver_factory: PermissionResolverFactory,
    storage_factory: Callable[[], Storage],
) -> None:
    with _tx(conn, scope):
        # 'running' is claimable too: a retried attempt finds the row as the failed one left it,
        # and one job per export, claimed SKIP LOCKED, means no second worker holds it.
        row = _Exports(conn, scope).one(
            "UPDATE report_export SET status='running', progress=%(progress)s "
            "WHERE org_id=%(org_id)s AND id=%(id)s AND status IN ('queued','running') "
            "AND NOT cancel_requested RETURNING *",
            {"id": export_id, "progress": Jsonb(JobProgress(0, 3, "Starting").as_json())},
        )
    if row is None:
        _cancelled(conn, scope, export_id)
        return
    requester = cast(UUID, row["requester_id"])
    target = _target(row)
    # Grants are read now, never carried from the request (P5).
    try:
        auth_target = _authorization_target(conn, scope, target)
    except ProblemError as problem:
        if problem.code != ErrorCode.NOT_FOUND:
            raise
        _fail(conn, scope, export_id, NO_ACCESS)
        return
    with resolver_factory(scope) as resolver:
        granted = resolver.granted_scopes(IdentityId(requester), "report.view")
        allowed = resolver.check(
            IdentityId(requester), "report.view", cast(TargetProtocol, auth_target)
        ).allowed
    if not allowed:
        _fail(conn, scope, export_id, NO_ACCESS)
        return
    if _cancelled(conn, scope, export_id):
        return
    _progress(conn, scope, job, export_id, 1, "Reading figures")
    request = cast(Row, row["request"])
    try:
        file, rows = build_export(
            conn,
            scope,
            requester,
            target,
            _view(request),
            cast(Format, row["format"]),
            cast(str, request["time_zone"]),
            Marks(cast(str, request["decimal_mark"]), cast(str, request["group_mark"])),
            granted=granted,
            max_rows=MAX_BACKGROUND_EXPORT_ROWS,
            audit=False,
        )
    except ProblemError as problem:
        too_large = dict(problem.checks or {}).get("problem") == "export_too_large"
        _fail(conn, scope, export_id, TOO_LARGE if too_large else BUILD_FAILED)
        return
    if _cancelled(conn, scope, export_id):
        return
    _progress(conn, scope, job, export_id, 2, "Saving the file")
    storage = storage_factory()
    key = opaque_storage_key()
    put_pending(conn, scope, storage, key, file.data, content_type=file.media_type)
    kept = False
    try:
        with _tx(conn, scope):
            done = _Exports(conn, scope).one(
                "UPDATE report_export SET status='done', storage_key=%(key)s, "
                "file_name=%(name)s, size_bytes=%(size)s, rows=%(rows)s, finished_at=now(), "
                "expires_at=now() + interval '7 days', progress=%(progress)s, "
                "request=request || %(window)s "
                "WHERE org_id=%(org_id)s AND id=%(id)s AND status='running' "
                "AND NOT cancel_requested RETURNING *",
                {
                    "id": export_id,
                    "key": key,
                    "name": file.filename,
                    "size": len(file.data),
                    "rows": rows,
                    "progress": Jsonb(JobProgress(3, 3, "Ready").as_json()),
                    "window": Jsonb({"window": list(file.window)}),
                },
            )
            if done is not None:  # after a cancel no row names the file, so its key stays pending
                settle_pending(conn, scope, key)
                _notify(conn, scope, done, "ready")
        kept = done is not None
    finally:
        if not kept:
            storage.delete(key)
    if not kept:
        _cancelled(conn, scope, export_id)  # a cancel that arrived after the last checkpoint


def export_job_handler(
    connect: Callable[[], Conn],
    resolver_factory: PermissionResolverFactory,
    storage_factory: Callable[[], Storage],
) -> Callable[[Job], None]:
    def handle(job: Job) -> None:
        scope = Scope(job.org_id)
        export_id = UUID(str(job.payload["export_id"]))
        try:
            with connect() as conn:
                _run(conn, scope, job, export_id, resolver_factory, storage_factory)
        except Exception as error:
            if job.attempts < job.max_attempts:
                raise TransientJobError(type(error).__name__) from None
            try:
                with connect() as conn:
                    _fail(conn, scope, export_id, BUILD_FAILED)
            except Exception as unmarked:
                _monitor("report_export_stuck", scope, export_id, unmarked)
            raise PermanentJobError(type(error).__name__) from None

    return handle


_DUE = "org_id=%(org_id)s AND status='done' AND expires_at < now()"


def enqueue_purge_due(conn: Conn) -> int:
    """Queue one purge for each organization holding an expired file (D-61)."""
    # ponytail: organizations without members are not enumerated (as reporting.enqueue_due).
    with conn.transaction():
        orgs = conn.execute(
            "SELECT DISTINCT org_id FROM identity_membership ORDER BY org_id"
        ).fetchall()
    queued = 0
    for found in orgs:
        scope = Scope(cast(UUID, found[0]))
        with correlation_context(PURGE_JOB_KIND), _tx(conn, scope):
            if _Exports(conn, scope).rows(f"SELECT id FROM report_export WHERE {_DUE} LIMIT 1"):
                JobQueue(cast(JobConnection, conn), scope).enqueue(PURGE_JOB_KIND, {})
                queued += 1
    return queued


def purge_job_handler(
    connect: Callable[[], Conn], storage_factory: Callable[[], Storage]
) -> Callable[[Job], None]:
    def handle(job: Job) -> None:
        scope = Scope(job.org_id)
        storage = storage_factory()
        with connect() as conn:
            with _tx(conn, scope):
                due = _Exports(conn, scope).rows(
                    f"SELECT id, storage_key FROM report_export WHERE {_DUE}"
                )
            for row in due:
                # Object first: a failure in between leaves a row the next purge finds again.
                storage.delete(cast(str, row["storage_key"]))
                with _tx(conn, scope):
                    _Exports(conn, scope).rows(
                        "UPDATE report_export SET status='expired', storage_key=NULL "
                        "WHERE org_id=%(org_id)s AND id=%(id)s AND status='done' RETURNING id",
                        {"id": row["id"]},
                    )

    return handle
