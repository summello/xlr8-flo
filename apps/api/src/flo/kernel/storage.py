"""Compatibility composition surface for the kernel Storage port."""

from __future__ import annotations

import secrets
import sys
from collections.abc import Callable, Mapping
from typing import Any, cast
from uuid import UUID

import psycopg
from botocore.exceptions import ClientError  # type: ignore[import-untyped]
from psycopg.conninfo import make_conninfo

from flo.kernel.adapters.r2 import R2Storage, _configured_s3_client, create_r2_storage
from flo.kernel.adapters.s3_local import LocalS3Storage, create_local_s3_storage
from flo.kernel.config import Settings
from flo.kernel.db.repo import ScopedRepo
from flo.kernel.jobs.queue import Job, JobConnection, JobQueue
from flo.kernel.jobs.runner import TransientJobError
from flo.kernel.logging import correlation_context
from flo.kernel.ports.storage import Storage, opaque_storage_key
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction

__all__ = [
    "LocalS3Storage",
    "R2Storage",
    "Storage",
    "create_storage",
    "enqueue_pending_purge",
    "ensure_bucket",
    "opaque_storage_key",
    "pending_purge_handler",
    "put_pending",
    "settle_pending",
    "verify_storage_round_trip",
]


def create_storage(settings: Settings) -> Storage:
    """Build the configured provider while keeping callers on the port."""

    if settings.storage_provider == "local":
        return create_local_s3_storage(settings)
    return create_r2_storage(settings)


PENDING_PURGE_JOB_KIND = "pending-object-purge"
# No request or job runs longer than an hour on Cloud Run, so a key this old has no upload left.
_ABANDONED = "org_id = %(org_id)s AND created_at < now() - interval '24 hours'"

type Conn = psycopg.Connection[Any]


class _Pending(ScopedRepo[object]):
    """`pending_object`: keys whose object may exist while no row names it (E30-S13 P1)."""

    def __init__(self, connection: Conn, scope: Scope) -> None:
        super().__init__(connection, scope)
        self._connection = connection

    def rows(self, query: str, params: Mapping[str, object] | None = None) -> list[Any]:
        return self._connection.execute(query, self.scoped_params(params)).fetchall()


def _tx(connection: Conn, scope: Scope):  # type: ignore[no-untyped-def]
    return tenant_transaction(cast(RlsSession, connection), scope)


def _own(connection: Conn) -> Conn:
    info = connection.info
    return psycopg.connect(make_conninfo(info.dsn, password=info.password))


def put_pending(
    connection: Conn, scope: Scope, storage: Storage, key: str, data: bytes, *, content_type: str
) -> None:
    """Upload an object whose row is still to be written. The key is committed first, on its own
    connection: the caller may be inside a transaction that dies with the process. Whoever writes
    the row calls `settle_pending` in the same transaction; otherwise the purge deletes the object
    a day later."""
    with _own(connection) as own, _tx(own, scope):
        _Pending(own, scope).rows(
            "INSERT INTO pending_object (storage_key, org_id) VALUES (%(key)s, %(org_id)s) "
            "RETURNING storage_key",
            {"key": key},
        )
    storage.put(key, data, content_type=content_type)


def discard_pending(connection: Conn, scope: Scope, storage: Storage, key: str) -> None:
    """Undo `put_pending` after a refusal: the object, then its key, again on its own connection
    because the caller's transaction is about to roll back. The caller has rolled back its own
    `settle_pending` first, which would hold the row. If the delete fails the key stays, and the
    purge tries again a day later."""
    storage.delete(key)
    with _own(connection) as own, _tx(own, scope):
        settle_pending(own, scope, key)


def settle_pending(connection: Conn, scope: Scope, key: str) -> None:
    """A row names the object from now on. Call it in the transaction that writes that row."""
    _Pending(connection, scope).rows(
        "DELETE FROM pending_object WHERE org_id = %(org_id)s AND storage_key = %(key)s "
        "RETURNING storage_key",
        {"key": key},
    )


def enqueue_pending_purge(connection: Conn) -> int:
    """Queue one purge for each organization with an abandoned key."""
    with connection.transaction():
        # Not the memberships, which an organization can lose. A withdrawn one has no code row and
        # takes no jobs, so withdrawal is refused while it has a key here.
        found = connection.execute("SELECT org_id FROM organization_code ORDER BY org_id")
        scopes = [Scope(cast(UUID, row[0])) for row in found.fetchall()]
    queued = 0
    for scope in scopes:
        with correlation_context(PENDING_PURGE_JOB_KIND), _tx(connection, scope):
            if _Pending(connection, scope).rows(
                f"SELECT 1 FROM pending_object WHERE {_ABANDONED} LIMIT 1"
            ):
                JobQueue(cast(JobConnection, connection), scope).enqueue(PENDING_PURGE_JOB_KIND, {})
                queued += 1
    return queued


def pending_purge_handler(
    connect: Callable[[], Conn], storage_factory: Callable[[], Storage]
) -> Callable[[Job], None]:
    def handle(job: Job) -> None:
        scope = Scope(job.org_id)
        storage = storage_factory()
        with connect() as connection:
            with _tx(connection, scope):
                due = _Pending(connection, scope).rows(
                    f"SELECT storage_key FROM pending_object WHERE {_ABANDONED} ORDER BY created_at"
                )
            stuck = False
            for (key,) in due:
                try:
                    storage.delete(str(key))  # deleting an object that never arrived succeeds
                except Exception:
                    stuck = True  # its row stays for the next run; the others still go
                    continue
                with _tx(connection, scope):
                    settle_pending(connection, scope, str(key))
        if stuck:
            raise TransientJobError("an abandoned object would not delete")

    return handle


def verify_storage_round_trip(storage: Storage) -> None:
    """Write, read, and remove one opaque smoke object through the port."""

    key = opaque_storage_key()
    payload = secrets.token_bytes(32)
    stored = False
    try:
        storage.put(key, payload, content_type="application/octet-stream")
        stored = True
        if storage.get(key) != payload:
            raise RuntimeError("storage round-trip payload did not match")
    finally:
        if stored:
            storage.delete(key)


def ensure_bucket(settings: Settings) -> None:
    """Create the configured bucket if it is missing; idempotent, other errors propagate."""

    client = _configured_s3_client(settings)
    try:
        client.head_bucket(Bucket=settings.storage_bucket)
    except ClientError as exc:
        code = str(exc.response.get("Error", {}).get("Code"))
        if code not in {"404", "NoSuchBucket", "NotFound"}:
            raise
        client.create_bucket(Bucket=settings.storage_bucket)


def main() -> int:
    """Run the production storage smoke check without disclosing SDK failures."""

    if sys.argv[1:] == ["ensure-bucket"]:
        ensure_bucket(Settings())
        print("storage bucket ready")
        return 0
    try:
        verify_storage_round_trip(create_storage(Settings()))
    except Exception:
        print("storage round-trip failed; inspect provider audit logs", file=sys.stderr)
        return 1
    print("storage round-trip passed and the smoke object was deleted")
    return 0


if __name__ == "__main__":
    sys.exit(main())
