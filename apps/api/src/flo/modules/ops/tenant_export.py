"""Unattended full export of a tenant's data and attachments (E18-S07, TEN-008, COMP-005).

The one sanctioned exception to the module-boundary rule: this reads every table that carries an
`org_id` through SQL scoped by that column, inside a tenant transaction, because an export that
named its tables would silently miss the next one a migration adds.

Layout: `data-1.zip` (a CSV per table, `users.csv`, `manifest.json`) then `files-N.zip` holding the
attachment objects, at most PART_BYTES of input each. One job per part; each enqueues the next.
"""

import csv
import io
import json
import logging
import re
import unicodedata
import zipfile
from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from hashlib import sha256
from typing import cast
from uuid import UUID, uuid4

import psycopg
from psycopg import sql
from psycopg.pq import TransactionStatus
from psycopg.rows import dict_row
from psycopg.types.json import Jsonb
from pydantic import BaseModel

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.csv_safe import defuse
from flo.kernel.db.repo import ScopedRepo
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.jobs.queue import Job, JobConnection, JobQueue
from flo.kernel.jobs.runner import PermanentJobError, TransientJobError
from flo.kernel.logging import correlation_context
from flo.kernel.ports.storage import Storage, opaque_storage_key
from flo.kernel.storage import put_pending, settle_pending
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, set_local_org, tenant_transaction
from flo.modules.notifications.service import notify
from flo.modules.ops.retention_map import audit_tables

EXPORT_JOB_KIND = "tenant-export-part"
PURGE_JOB_KIND = "tenant-export-purge"
# ponytail: a part is built in memory; add a streaming `Storage.put` if this cap must rise.
PART_BYTES = 100 * 1024 * 1024
LINK = "/settings/data-export"
BUILD_FAILED = "The export could not be built. Try again."

# Tables with an `org_id` that are never business data: credentials, queues, replay keys, and
# this export's own bookkeeping. A literal list, so adding to it is a reviewed decision.
EXCLUDED: dict[str, str] = {
    "auth_session": "session token hashes",
    "invitation_token": "invitation token hashes",
    "idempotency_key": "replay keys",
    "job": "queue rows",
    "outbox": "queue rows",
    "pending_object": "uploads in flight and storage keys",
    "report_export": "export bookkeeping and storage keys",
    "tenant_export": "this export's own table",
    "tenant_export_part": "this export's own table",
}
# Migration rollback notes (`migration_<revision>_...`) carry an org_id but are not business data.
EXCLUDED_PREFIX = "migration_"
# Bid content is sealed until the RFQ deadline (SRC-007, sealing.visible): the export, like every
# read path, leaves these rows and the bid attachments' bytes out until then.
# Operator decision, 18 Dec 2026 (option a): sealed bids stay out of the export until the deadline.
_OPEN = "now() >= r.deadline_at"
SEALED_ROWS: dict[str, str] = {
    "bid": (
        "EXISTS (SELECT 1 FROM rfq r WHERE r.org_id = bid.org_id AND r.id = bid.rfq_id AND "
        + _OPEN
        + ")"
    ),
    **{
        t: (
            "EXISTS (SELECT 1 FROM bid b JOIN rfq r ON r.org_id = b.org_id AND r.id = b.rfq_id "
            f"WHERE b.org_id = {t}.org_id AND b.id = {t}.bid_id AND " + _OPEN + ")"
        )
        for t in ("bid_line", "bid_requirement")
    },
}


def _sealed_bid(org: str, bid_id: str) -> str:
    """SQL: the bid is still sealed (its RFQ's deadline has not passed)."""
    return (
        "EXISTS (SELECT 1 FROM bid b JOIN rfq r ON r.org_id = b.org_id AND r.id = b.rfq_id "
        f"WHERE b.org_id = {org} AND b.id = {bid_id} AND now() < r.deadline_at)"
    )


def _on_sealed_bid(owner: str, table: str, key: str, doc: str) -> str:
    """SQL: `owner.key` names a row of `table` attached to a sealed bid."""
    return (
        f"EXISTS (SELECT 1 FROM {table} d WHERE d.org_id = {owner}.org_id AND d.id = {owner}.{key} "
        f"AND d.document_type = 'bid' AND {_sealed_bid('d.org_id', 'd.' + doc)})"
    )


# A bid's notes and evidence are bid content too (bid_attachments_sealed): their rows stay out,
# and the audit rows that carry their text lose before/after, until the deadline.
SEALED_ROWS["note"] = (
    "NOT (note.document_type = 'bid' AND " + _sealed_bid("note.org_id", "note.document_id") + ")"
)
SEALED_ROWS["note_revision"] = "NOT " + _on_sealed_bid(
    "note_revision", "note", "note_id", "document_id"
)
SEALED_ROWS["attachment_version"] = "NOT " + _on_sealed_bid(
    "attachment_version", "attachment", "attachment_id", "document_id"
)
REDACTED_COLUMNS = frozenset({"before", "after"})
# The operator's private note on a legal hold (E18-S13 P3): never the tenant's to download.
OPERATOR_NOTE = "org.legal_hold_set"


def _audit_sealed(t: str) -> str:
    """SQL: audit table `t` row carries text of a still-sealed bid: its notes and evidence, or a
    bid replacement's reason (written against the RFQ)."""
    return (
        f"({t}.target_type = 'note' AND "
        + _on_sealed_bid(t, "note", "target_id", "document_id")
        + f") OR ({t}.target_type = 'attachment' AND "
        + _on_sealed_bid(t, "attachment", "target_id", "document_id")
        + f") OR ({t}.target_type = 'rfq' AND split_part({t}.action, '.', 1) = 'bid' AND "
        + f"EXISTS (SELECT 1 FROM rfq r WHERE r.org_id = {t}.org_id AND r.id = {t}.target_id "
        + "AND now() < r.deadline_at))"
    )


def _redaction(table: str) -> tuple[frozenset[str], str]:
    """Audit rows (the table and any detached partition) lose before/after while sealed."""
    if table == "audit_log" or re.fullmatch(r"audit_log_\d{4}_\d{2}", table):
        return REDACTED_COLUMNS, _audit_sealed(table)
    return frozenset(), ""


# Only these scan states may leave the server (E19-S04 P4, ACC-009).
READABLE_SCANS = ("basic_checks_passed", "clean")
# Columns that are storage keys or secrets inside a table that is otherwise exported.
DROP_COLUMNS: dict[str, frozenset[str]] = {
    "attachment_version": frozenset({"storage_key"}),
    # The operator's own note about the tenant (E18-S08), never theirs to download.
    "organization_code": frozenset({"legal_hold_reason"}),
}
SECRET_COLUMN = re.compile(r"password|secret|token|hash|ciphertext", re.IGNORECASE)
# Columns the gate above matches that were reviewed and hold no secret.
REVIEWED_COLUMNS = frozenset({("import_row", "state_token")})
_NUMERIC = frozenset({"smallint", "integer", "bigint", "numeric", "real", "double precision"})
_TIMESTAMP = "timestamp with time zone"

Conn = psycopg.Connection[tuple[object, ...]]
Row = dict[str, object]
logger = logging.getLogger(__name__)


class UnreviewedSecretColumn(RuntimeError):
    """An exported column looks like a secret and is neither dropped nor reviewed: fail closed."""


class _Failure(Exception):
    """A failure whose message is safe to show the requester."""


class TenantExportPartRead(BaseModel):
    n: int
    file_name: str
    size_bytes: int
    sha256: str


class TenantExportRead(BaseModel):
    id: UUID
    status: str
    error: str | None
    created_at: datetime
    finished_at: datetime | None
    expires_at: datetime | None
    parts: list[TenantExportPartRead]


class _Q(ScopedRepo[Row]):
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


# -- what is exported ------------------------------------------------------------------------


def export_tables(conn: Conn) -> dict[str, list[tuple[str, str]]]:
    """Table -> [(column, type)] for every base table with an `org_id`, read from the catalog.

    A partition attached to a partitioned table is read through its parent; a detached one is an
    ordinary table and appears on its own; views are never listed."""
    found = conn.execute(
        "SELECT c.relname, a.attname, a.atttypid::regtype::text "
        "FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
        "JOIN pg_attribute a ON a.attrelid = c.oid AND a.attnum > 0 AND NOT a.attisdropped "
        "WHERE n.nspname = 'public' AND c.relkind IN ('r', 'p') AND NOT c.relispartition "
        "AND EXISTS (SELECT 1 FROM pg_attribute o WHERE o.attrelid = c.oid "
        "AND o.attname = 'org_id' AND NOT o.attisdropped) "
        "ORDER BY c.relname, a.attnum"
    ).fetchall()
    tables: dict[str, list[tuple[str, str]]] = {}
    for table, column, kind in cast(list[tuple[str, str, str]], found):
        if (
            table in EXCLUDED
            or table.startswith(EXCLUDED_PREFIX)
            or column in DROP_COLUMNS.get(table, ())
        ):
            continue
        if SECRET_COLUMN.search(column) and (table, column) not in REVIEWED_COLUMNS:
            raise UnreviewedSecretColumn(f"{table}.{column}")
        tables.setdefault(table, []).append((column, kind))
    return tables


def _cell(value: str | None, kind: str) -> str:
    """CSV cells are text; a text cell that a spreadsheet would run as a formula is defused (P3)."""
    if value is None:
        return ""
    return value if kind in _NUMERIC else defuse(value)


def _csv(
    cursor: psycopg.Cursor[tuple[object, ...]], columns: list[tuple[str, str]]
) -> tuple[bytes, int]:
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow([name for name, _ in columns])
    count = 0
    for row in cursor:
        writer.writerow(
            [_cell(cast("str | None", v), kind) for v, (_, kind) in zip(row, columns, strict=True)]
        )
        count += 1
    return buffer.getvalue().encode(), count


def _select(table: str, columns: list[tuple[str, str]]) -> sql.Composed:
    redact = _redaction(table)

    def expr(name: str, kind: str) -> sql.Composable:
        ident = sql.Identifier(name)
        hidden = [redact[1]] if name in redact[0] else []
        if redact[0] and name in {"reason", *REDACTED_COLUMNS}:
            hidden.append(f"{table}.action = '{OPERATOR_NOTE}'")
        if hidden:
            return sql.SQL(
                f"CASE WHEN {' OR '.join(f'({h})' for h in hidden)} THEN NULL ELSE {{}}::text END"
            ).format(ident)
        if kind == _TIMESTAMP:
            return sql.SQL(
                "to_char({} AT TIME ZONE 'UTC', 'YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')"
            ).format(ident)
        return sql.SQL("{}::text").format(ident)

    return sql.SQL("SELECT {} FROM public.{} WHERE org_id = %(org_id)s{}").format(
        sql.SQL(", ").join(expr(n, k) for n, k in columns),
        sql.Identifier(table),
        sql.SQL(f" AND {SEALED_ROWS[table]}" if table in SEALED_ROWS else ""),
    )


def _users(tables: list[str]) -> sql.Composed:
    """Members, then everyone this organization removed (E30-S13 P13). A removed person's profile is
    theirs and their other organizations', so their address is the one this organization's own audit
    row recorded at the time; an accepted invitation shows who else was once a member."""
    removed = sql.SQL(" UNION ALL ").join(
        sql.SQL(
            "SELECT target_id AS id, before->>'email' AS email, occurred_at FROM public.{} "
            "WHERE org_id = %(org_id)s AND action = 'identity.deactivate'"
        ).format(sql.Identifier(table))
        for table in tables
    )
    return sql.SQL(
        "SELECT i.id::text, i.email, i.display_name, i.status FROM identity i "
        "JOIN identity_membership m ON m.identity_id = i.id WHERE m.org_id = %(org_id)s "
        "UNION ALL (SELECT DISTINCT ON (r.id) r.id::text, r.email, NULL, 'removed' FROM ({} "
        "UNION ALL SELECT used_by, NULL, NULL FROM invitation "
        "WHERE org_id = %(org_id)s AND used_by IS NOT NULL) r "
        "WHERE NOT EXISTS (SELECT 1 FROM identity_membership m "
        "WHERE m.org_id = %(org_id)s AND m.identity_id = r.id) "
        "ORDER BY r.id, r.occurred_at DESC NULLS LAST)"
    ).format(removed)


_USER_COLUMNS = [("id", "text"), ("email", "text"), ("display_name", "text"), ("status", "text")]


def _component(name: str) -> str:
    """One ZIP path component: no separator, control or NUL character (so no `..` segment can
    form, and the `<version>_` prefix keeps equal names apart)."""
    clean = "".join(
        "_" if c in "/\\" or unicodedata.category(c).startswith("C") else c for c in name
    ).strip()
    return clean or "file"


def _snapshot(
    conn: Conn, scope: Scope, export_id: UUID
) -> tuple[bytes, dict[str, object], list[list[Row]]]:
    """The data part, its manifest and the attachment plan, from one REPEATABLE READ snapshot."""
    params = {"org_id": scope.org_id}
    files: dict[str, dict[str, object]] = {}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:

        def add(path: str, data: bytes, **facts: object) -> None:
            archive.writestr(path, data)
            files[path] = {"sha256": sha256(data).hexdigest(), **facts}

        with conn.transaction():
            conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
            set_local_org(cast(RlsSession, conn), scope.org_id)
            for table, columns in export_tables(conn).items():
                with conn.cursor() as cursor:
                    cursor.execute(_select(table, columns), params)
                    data, count = _csv(cursor, columns)
                add(f"data/{table}.csv", data, rows=count, columns=[n for n, _ in columns])
            with conn.cursor() as cursor:
                cursor.execute(_users(audit_tables(conn)), params)
                data, count = _csv(cursor, _USER_COLUMNS)
            add("data/users.csv", data, rows=count, columns=[n for n, _ in _USER_COLUMNS])
            versions = conn.execute(
                "SELECT v.attachment_id::text, v.version, v.display_name, v.storage_key, "
                "v.size_bytes, v.sha256, v.scan_status, EXISTS (SELECT 1 FROM attachment a "
                "JOIN bid b ON b.org_id = a.org_id AND b.id = a.document_id "
                "JOIN rfq r ON r.org_id = b.org_id AND r.id = b.rfq_id "
                "WHERE a.org_id = v.org_id AND a.id = v.attachment_id "
                "AND a.document_type = 'bid' AND now() < r.deadline_at) "
                "FROM attachment_version v WHERE v.org_id = %(org_id)s "
                "ORDER BY v.attachment_id, v.version",
                params,
            ).fetchall()
            sealed_bids = conn.execute(
                "SELECT count(*) FROM bid b JOIN rfq r ON r.org_id = b.org_id AND r.id = b.rfq_id "
                "WHERE b.org_id = %(org_id)s AND now() < r.deadline_at",
                params,
            ).fetchone()
        plan: list[list[Row]] = []
        withheld: list[Row] = []
        used = 0
        for attachment_id, version, name, key, size, digest, scan, sealed in versions:
            if sealed or scan not in READABLE_SCANS:
                # Listed, never zipped: sealed bid evidence, or a file that is not scan-cleared.
                withheld.append(
                    {
                        "attachment_id": attachment_id,
                        "version": version,
                        "bytes": size,
                        "sha256": digest,
                        "scan_status": scan,
                        "withheld": "sealed bid" if sealed else "scan status",
                    }
                )
                continue
            if not plan or (used and used + cast(int, size) > PART_BYTES):
                plan.append([])
                used = 0
            used += cast(int, size)
            plan[-1].append(
                {
                    "attachment_id": attachment_id,
                    "path": f"attachments/{attachment_id}/{version}_{_component(cast(str, name))}",
                    "key": key,
                    "bytes": size,
                    "sha256": digest,
                    "scan_status": scan,
                    "part": len(plan) + 1,
                }
            )
        names = ["data-1.zip", *(f"files-{i}.zip" for i in range(1, len(plan) + 1))]
        manifest: dict[str, object] = {
            "export_id": str(export_id),
            "generated_at": datetime.now(UTC).isoformat(),
            "files": files,
            # Storage keys stay in the plan: the manifest goes to the customer.
            "attachments": [
                {k: v for k, v in entry.items() if k != "key"} for part in plan for entry in part
            ]
            + withheld,
            # SRC-007: bid rows and bid evidence stay out until their RFQ's deadline passes.
            "sealed_bids": {
                "omitted_bids": cast(tuple[int], sealed_bids)[0],
                "tables": sorted(SEALED_ROWS),
            },
            "parts": [{"n": i, "file_name": name} for i, name in enumerate(names, 1)],
        }
        archive.writestr("manifest.json", json.dumps(manifest, indent=1))
    return out.getvalue(), manifest, plan


# -- request, list, download -------------------------------------------------------------------


def _audit(
    conn: Conn, scope: Scope, actor: AuditActor, action: str, export_id: UUID, after: Row
) -> None:
    audit_event(
        cast(AuditConnection, conn),
        scope,
        actor=actor,
        action=action,
        target_type="tenant_export",
        target_id=export_id,
        after=after,
    )


def _read(row: Row, parts: list[Row]) -> TenantExportRead:
    mine = [p for p in parts if p["export_id"] == row["id"]] if row["status"] == "done" else []
    return TenantExportRead.model_validate({**row, "parts": mine})


def request_export(conn: Conn, scope: Scope, requester: UUID) -> TenantExportRead:
    export_id = uuid4()
    with _tx(conn, scope):
        row = _Q(conn, scope).one(
            "INSERT INTO tenant_export (org_id, id, requester_id) "
            "VALUES (%(org_id)s, %(id)s, %(requester)s) "
            "ON CONFLICT (org_id) WHERE status IN ('queued', 'running') DO NOTHING RETURNING *",
            {"id": export_id, "requester": requester},
        )
        if row is None:
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="An export is already running. Wait for it to finish.",
                checks={"problem": "export_in_progress"},
            )
        JobQueue(cast(JobConnection, conn), scope).enqueue(
            EXPORT_JOB_KIND, {"export_id": str(export_id), "n": 1}, max_attempts=3
        )
        _audit(
            conn,
            scope,
            AuditActor(ActorKind.USER, requester),
            "tenant.export_requested",
            export_id,
            {},
        )
    return _read(row, [])


def list_exports(conn: Conn, scope: Scope, limit: int = 20) -> list[TenantExportRead]:
    with _tx(conn, scope):
        q = _Q(conn, scope)
        found = q.rows(
            "SELECT *, status = 'done' AND expires_at <= now() AS past FROM tenant_export "
            "WHERE org_id = %(org_id)s ORDER BY created_at DESC, id LIMIT %(limit)s",
            {"limit": limit},
        )
        # The purge may be late: past its date an export is expired, whatever is still stored.
        found = [{**r, "status": "expired"} if r.pop("past") else r for r in found]
        parts = q.rows(
            "SELECT export_id, n, file_name, size_bytes, sha256 FROM tenant_export_part "
            "WHERE org_id = %(org_id)s AND export_id = ANY(%(ids)s) ORDER BY n",
            {"ids": [r["id"] for r in found]},
        )
    return [_read(row, parts) for row in found]


def open_part(
    conn: Conn, scope: Scope, requester: UUID, export_id: UUID, n: int, storage: Storage
) -> tuple[bytes, str]:
    """The stored part of a finished export; anything else (foreign, expired, unknown) is a 404."""
    if conn.info.transaction_status != TransactionStatus.IDLE:
        conn.commit()  # the guards' reads are finished; the audit row must commit on its own
    with _tx(conn, scope):
        row = _Q(conn, scope).one(
            "SELECT p.file_name, p.storage_key FROM tenant_export_part p "
            "JOIN tenant_export e ON e.org_id = p.org_id AND e.id = p.export_id "
            "WHERE p.org_id = %(org_id)s AND p.export_id = %(id)s AND p.n = %(n)s "
            "AND e.status = 'done' AND e.expires_at > now() AND p.storage_key IS NOT NULL",
            {"id": export_id, "n": n},
        )
    if row is None:
        raise ProblemError(ErrorCode.NOT_FOUND)
    data = storage.get(cast(str, row["storage_key"]))
    with _tx(conn, scope):
        _audit(
            conn,
            scope,
            AuditActor(ActorKind.USER, requester),
            "tenant.export_downloaded",
            export_id,
            {"part": n},
        )
    return data, cast(str, row["file_name"])


# -- the part job ------------------------------------------------------------------------------


def _files_zip(storage: Storage, entries: list[Row], manifest: Row | None) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for entry in entries:
            try:
                archive.writestr(cast(str, entry["path"]), storage.get(cast(str, entry["key"])))
            except Exception:
                # ponytail: any read failure fails the export, naming the attachment; a transient
                # storage outage costs the customer one re-request.
                raise _Failure(
                    f"The file for attachment {entry['attachment_id']} is missing from storage."
                ) from None
        if manifest is not None:
            archive.writestr("manifest.json", json.dumps(manifest, indent=1))
    return out.getvalue()


def _run(conn: Conn, scope: Scope, export_id: UUID, n: int, storage: Storage) -> None:
    key = {"id": export_id, "n": n}
    with _tx(conn, scope):
        q = _Q(conn, scope)
        row = q.one(
            "UPDATE tenant_export SET status = 'running', updated_at = now() "
            "WHERE org_id = %(org_id)s AND id = %(id)s "
            "AND status IN ('queued', 'running') RETURNING *",
            key,
        )
        # Gone or failed meanwhile, or this part is already stored (a retried attempt).
        if row is None or q.one(
            "SELECT 1 AS found FROM tenant_export_part "
            "WHERE org_id = %(org_id)s AND export_id = %(id)s AND n = %(n)s",
            key,
        ):
            return
        built = q.rows(
            "SELECT n, file_name, size_bytes, sha256 FROM tenant_export_part "
            "WHERE org_id = %(org_id)s AND export_id = %(id)s ORDER BY n",
            key,
        )
    if n == 1:
        data, manifest, plan = _snapshot(conn, scope, export_id)
        name, last = "data-1.zip", not plan
    else:
        plan = cast(list[list[Row]], row["plan"])
        manifest = cast(Row, row["manifest"])
        name, last = f"files-{n - 1}.zip", n - 1 == len(plan)
        if last:
            by_n = {p["n"]: p for p in built}
            manifest = manifest | {
                "parts": [
                    p
                    | (
                        {"bytes": by_n[p["n"]]["size_bytes"], "sha256": by_n[p["n"]]["sha256"]}
                        if p["n"] in by_n
                        else {}
                    )
                    for p in cast(list[Row], manifest["parts"])
                ]
            }
        data = _files_zip(storage, plan[n - 2], manifest if last else None)
    stored = opaque_storage_key()
    kept = False
    try:
        # Inside the try: a put that reaches the bucket and then raises must still be deleted.
        put_pending(conn, scope, storage, stored, data, content_type="application/zip")
        with _tx(conn, scope):
            settle_pending(conn, scope, stored)
            q = _Q(conn, scope)
            q.rows(
                "INSERT INTO tenant_export_part (org_id, export_id, n, file_name, storage_key, "
                "size_bytes, sha256) VALUES (%(org_id)s, %(id)s, %(n)s, %(name)s, %(stored)s, "
                "%(size)s, %(sha)s) RETURNING n",
                key
                | {
                    "name": name,
                    "stored": stored,
                    "size": len(data),
                    "sha": sha256(data).hexdigest(),
                },
            )
            q.rows(
                "UPDATE tenant_export SET updated_at = now() "
                "WHERE org_id = %(org_id)s AND id = %(id)s RETURNING id",
                key,
            )
            if n == 1:
                q.rows(
                    "UPDATE tenant_export SET plan = %(plan)s, manifest = %(manifest)s "
                    "WHERE org_id = %(org_id)s AND id = %(id)s RETURNING id",
                    key | {"plan": Jsonb(plan), "manifest": Jsonb(manifest)},
                )
            if last:
                done = q.one(
                    "UPDATE tenant_export SET status = 'done', finished_at = now(), "
                    "expires_at = now() + interval '7 days' "
                    "WHERE org_id = %(org_id)s AND id = %(id)s AND status = 'running' RETURNING *",
                    key,
                )
                if done is not None:
                    _notify(conn, scope, done, "ready")
            else:
                JobQueue(cast(JobConnection, conn), scope).enqueue(
                    EXPORT_JOB_KIND, {"export_id": str(export_id), "n": n + 1}, max_attempts=3
                )
        kept = True
    finally:
        if not kept:
            storage.delete(stored)


def _notify(conn: Conn, scope: Scope, row: Row, outcome: str) -> None:
    notify(
        conn,
        scope,
        event=f"tenant.export.{outcome}",
        recipients=[cast(UUID, row["requester_id"])],
        link=LINK,
        reference=None,
        context={"export_id": str(row["id"])},
        idempotency_key=f"tenant-export:{row['id']}:{outcome}",
    )


def _delete_stored(q: _Q, storage: Storage, export_id: UUID) -> None:
    """Delete each stored part and clear its key only once that object is gone. A key whose
    delete failed stays, so the purge job (which retries failed exports) finds it again."""
    for part in q.rows(
        "SELECT n, storage_key FROM tenant_export_part WHERE org_id = %(org_id)s "
        "AND export_id = %(id)s AND storage_key IS NOT NULL ORDER BY n",
        {"id": export_id},
    ):
        try:
            storage.delete(cast(str, part["storage_key"]))
        except Exception:
            logger.error("tenant_export_delete_failed export_id=%s n=%s", export_id, part["n"])
            continue
        q.rows(
            "UPDATE tenant_export_part SET storage_key = NULL WHERE org_id = %(org_id)s "
            "AND export_id = %(id)s AND n = %(n)s RETURNING n",
            {"id": export_id, "n": part["n"]},
        )


def _fail(
    conn: Conn,
    scope: Scope,
    export_id: UUID,
    message: str,
    storage: Storage,
    *,
    only_if_stale: bool = False,
) -> None:
    """Mark the export failed and delete what it stored, so a failure leaves no object behind."""
    with _tx(conn, scope):
        q = _Q(conn, scope)
        row = q.one(
            "UPDATE tenant_export SET status = 'failed', error = %(error)s, finished_at = now() "
            "WHERE org_id = %(org_id)s AND id = %(id)s AND status IN ('queued', 'running')"
            + (" AND updated_at < now() - interval '1 hour'" if only_if_stale else "")
            + " RETURNING *",
            {"id": export_id, "error": message},
        )
        if row is None:
            return
        _delete_stored(q, storage, export_id)
        _audit(
            conn,
            scope,
            AuditActor(ActorKind.JOB),
            "tenant.export_failed",
            export_id,
            {"error": message},
        )
        _notify(conn, scope, row, "failed")


def export_job_handler(
    connect: Callable[[], Conn], storage_factory: Callable[[], Storage]
) -> Callable[[Job], None]:
    def handle(job: Job) -> None:
        scope = Scope(job.org_id)
        export_id = UUID(str(job.payload["export_id"]))
        storage = storage_factory()
        try:
            with connect() as conn:
                _run(conn, scope, export_id, int(cast(int, job.payload["n"])), storage)
        except _Failure as failure:
            with connect() as conn:
                _fail(conn, scope, export_id, str(failure), storage)
        except Exception as error:
            if job.attempts < job.max_attempts:
                raise TransientJobError(type(error).__name__) from None
            try:
                with connect() as conn:
                    _fail(conn, scope, export_id, BUILD_FAILED, storage)
            except Exception:
                logger.error("tenant_export_stuck export_id=%s", export_id)
            raise PermanentJobError(type(error).__name__) from None

    return handle


# -- purge after seven days (D-61), retried cleanup of failed exports, and stuck exports ---------

# Done and past its week, or failed with an object that would not delete.
_DUE = (
    "org_id = %(org_id)s AND ((status = 'done' AND expires_at < now()) OR (status = 'failed' "
    "AND EXISTS (SELECT 1 FROM tenant_export_part p WHERE p.org_id = tenant_export.org_id "
    "AND p.export_id = tenant_export.id AND p.storage_key IS NOT NULL)))"
)
_STUCK = (
    "org_id = %(org_id)s AND status IN ('queued', 'running') "
    "AND updated_at < now() - interval '1 hour'"
)
STUCK = "The export did not finish. Request it again."


def _orgs(conn: Conn) -> list[Scope]:
    # ponytail: organizations without members are not enumerated (as reporting.enqueue_purge_due).
    with conn.transaction():
        found = conn.execute("SELECT DISTINCT org_id FROM identity_membership ORDER BY org_id")
        return [Scope(cast(UUID, row[0])) for row in found.fetchall()]


def enqueue_purge_due(conn: Conn) -> int:
    """Queue one purge for each organization holding an expired export or a failed one that still
    holds an object."""
    queued = 0
    for scope in _orgs(conn):
        with correlation_context(PURGE_JOB_KIND), _tx(conn, scope):
            if _Q(conn, scope).rows(f"SELECT id FROM tenant_export WHERE {_DUE} LIMIT 1"):
                JobQueue(cast(JobConnection, conn), scope).enqueue(PURGE_JOB_KIND, {})
                queued += 1
    return queued


def fail_stuck(conn: Conn, storage_factory: Callable[[], Storage]) -> int:
    """Fail every open export that made no progress for an hour (its worker died), so the tenant
    is not locked out by the one-open-export rule; its stored parts are deleted."""
    failed = 0
    for scope in _orgs(conn):
        with _tx(conn, scope):
            stuck = _Q(conn, scope).rows(f"SELECT id FROM tenant_export WHERE {_STUCK}")
        for export in stuck:
            with correlation_context(PURGE_JOB_KIND):
                _fail(
                    conn,
                    scope,
                    cast(UUID, export["id"]),
                    STUCK,
                    storage_factory(),
                    only_if_stale=True,  # progress since the selection above keeps it alive
                )
            failed += 1
    return failed


def purge_job_handler(
    connect: Callable[[], Conn], storage_factory: Callable[[], Storage]
) -> Callable[[Job], None]:
    def handle(job: Job) -> None:
        scope = Scope(job.org_id)
        storage = storage_factory()
        with connect() as conn:
            with _tx(conn, scope):
                due = _Q(conn, scope).rows(f"SELECT id FROM tenant_export WHERE {_DUE}")
            stuck = False
            for export in due:
                # Objects first, each key cleared after its own delete: a failure in between
                # leaves what the next purge finds again; the other exports are still purged.
                with _tx(conn, scope):
                    q = _Q(conn, scope)
                    _delete_stored(q, storage, cast(UUID, export["id"]))
                    left = q.rows(
                        "SELECT n FROM tenant_export_part WHERE org_id = %(org_id)s "
                        "AND export_id = %(id)s AND storage_key IS NOT NULL",
                        {"id": export["id"]},
                    )
                    if left:
                        stuck = True
                        continue
                    q.rows(
                        "UPDATE tenant_export SET status = 'expired' WHERE org_id = %(org_id)s "
                        "AND id = %(id)s AND status = 'done' RETURNING id",
                        {"id": export["id"]},
                    )
            if stuck:
                raise TransientJobError("an export object would not delete")  # retried

    return handle
