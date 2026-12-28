"""Operator-only tenant deletion (E18-S08; TEN-009, PRIV-003, PRIV-006, AUD-008, D-70).

    python -m flo.modules.org.deletion hold --org-code X --reason TEXT
    python -m flo.modules.org.deletion release --org-code X
    python -m flo.modules.org.deletion set-retention --org-code X --years N
    python -m flo.modules.org.deletion delete --org-code X --confirm X --reason TEXT
    python -m flo.modules.org.deletion resume --org-id U
    python -m flo.modules.org.deletion certificate --org-code X [--org-id U]
    python -m flo.modules.org.deletion adopt --org-id U

A withdrawn organization has no code: `hold`, `release`, `set-retention` and `delete` take
`--org-id U` instead of `--org-code X` (E30-S04). `adopt` records one withdrawn before that.

Money, audit and approval history stays, de-identified; `ops/retention_map.py` says what happens
to each table. Like the tenant export, this reaches other modules' tables by SQL scoped by
`org_id`: the sanctioned exception to the module boundary. Exit 3: refused, nothing changed.

ponytail: retained records are never purged at `retain_until` (8 years out). Upgrade path: a
purge command driven by `tenant_deletion.retain_until`, before the first one falls due.
"""

from __future__ import annotations

import argparse
import json
import secrets
import sys
from collections.abc import Sequence
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, cast
from uuid import UUID

import psycopg
from psycopg import sql
from psycopg.types.json import Jsonb

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.identity import IdentityId
from flo.kernel.identity.hashing import build_argon2_hasher
from flo.kernel.logging import correlation_context
from flo.kernel.ports.storage import Storage
from flo.kernel.storage import create_storage
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    IdentityAuthorizationService,
)
from flo.modules.ops.service import (
    APPEND_ONLY,
    BACKUP_RETENTION_DAYS,
    BY_SERVICE,
    DELETE,
    IDENTITY_COLUMNS,
    KEPT_ATTACHMENTS,
    PO_ISSUED,
    RETAIN,
    RETENTION,
    Deidentify,
    audit_tables,
)
from flo.modules.org.provisioning import BUSINESS_TABLES

type Connection = psycopg.Connection[tuple[object, ...]]

# P20: a request admitted before the suspension can still be running; twice the Cloud Run timeout.
DRAIN_MARGIN = timedelta(minutes=10)
# Holds personal or whole-tenant content, so never kept.
EXPORT_KEYS = ("report_export", "tenant_export_part")


class Refused(Exception):
    """A precondition failed; the transaction rolls back and nothing is changed."""


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat()


def digest(certificate: object) -> str:
    """P7: SHA-256 of the canonical bytes; a jsonb round trip does not change them."""
    return sha256(
        json.dumps(certificate, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()
    ).hexdigest()


def _rows(conn: Connection, query: str | sql.Composable, params: object = None) -> list[Any]:
    return conn.execute(cast(Any, query), cast(Any, params)).fetchall()


def _count(conn: Connection, table: str, org_id: UUID, where: str = "true") -> int:
    query = sql.SQL("SELECT count(*) FROM {} WHERE org_id = %s AND ").format(
        sql.Identifier(table)
    ) + sql.SQL(cast(Any, where))
    return cast(int, _rows(conn, query, (org_id,))[0][0])


def _audit(
    conn: Connection,
    scope: Scope,
    action: str,
    *,
    reason: str | None = None,
    after: dict[str, object] | None = None,
) -> None:
    audit_event(
        cast(AuditConnection, conn),
        scope,
        actor=AuditActor(ActorKind.SYSTEM),
        action=action,
        target_type="organization",
        target_id=scope.org_id,
        reason=reason,
        after=after,
    )


def _lock_withdrawn(
    conn: Connection, org_id: UUID
) -> tuple[str, int, str | None, list[UUID], datetime, datetime]:
    """Lock a withdrawn, not yet deleted organization: (code, years, hold, people, when, now)."""
    row = conn.execute(
        "SELECT code, retention_years, legal_hold_reason, identity_ids, withdrawn_at, now() "
        "FROM tenant_withdrawal WHERE org_id = %s FOR UPDATE",
        (org_id,),
    ).fetchone()
    if row is None:
        raise Refused(f"no withdrawn organization has id {org_id}")
    # Read after the lock, so a deletion that just committed is seen.
    if _rows(conn, "SELECT 1 FROM tenant_deletion WHERE org_id = %s", (org_id,)):
        raise Refused("the organization is already deleted")
    return cast("tuple[str, int, str | None, list[UUID], datetime, datetime]", row)


def _change_setting(
    conn: Connection,
    org_code: str | None,
    org_id: UUID | None,
    column: str,
    value: object,
    action: str,
    reason: str | None,
) -> None:
    """One column of a live organization's code row, or of a withdrawn one's record."""
    code = None if org_code is None else org_code.upper()
    with conn.transaction(), correlation_context(code or str(org_id)):
        if code is None:
            table = "tenant_withdrawal"
            assert org_id is not None
            people = _lock_withdrawn(conn, org_id)[3]
            if action == "org.legal_hold_set":
                # A deletion elsewhere locks a shared person, then looks for holds. Taking the same
                # locks makes the two queue: it sees this hold, or this hold comes after it.
                conn.execute(
                    "SELECT 1 FROM identity WHERE id = ANY(%s) ORDER BY id FOR UPDATE", (people,)
                )
        else:
            table = "organization_code"
            row = conn.execute(
                "SELECT org_id FROM organization_code WHERE code = %s FOR UPDATE", (code,)
            ).fetchone()
            if row is None:
                raise Refused(f"no organization has code {code}")
            org_id = cast(UUID, row[0])
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, conn), scope):
            conn.execute(
                sql.SQL("UPDATE {} SET {} = %s WHERE org_id = %s").format(
                    sql.Identifier(table), sql.Identifier(column)
                ),
                (value, scope.org_id),
            )
            _audit(conn, scope, action, reason=reason, after={column: value})


def hold(conn: Connection, org_code: str | None, reason: str, org_id: UUID | None = None) -> None:
    if not reason.strip():
        raise Refused("a legal hold needs a reason")
    _change_setting(
        conn, org_code, org_id, "legal_hold_reason", reason, "org.legal_hold_set", reason
    )


def release(conn: Connection, org_code: str | None, org_id: UUID | None = None) -> None:
    _change_setting(
        conn, org_code, org_id, "legal_hold_reason", None, "org.legal_hold_released", None
    )


def set_retention(
    conn: Connection, org_code: str | None, years: int, org_id: UUID | None = None
) -> None:
    if not 1 <= years <= 30:
        raise Refused("retention must be 1 to 30 years")
    _change_setting(conn, org_code, org_id, "retention_years", years, "org.retention_set", None)


def _identities(conn: Connection, org_id: UUID) -> tuple[list[UUID], list[UUID]]:
    """(everyone here, those with no other membership), locked in id order (P10, P18)."""
    everyone = [
        r[0]
        for r in _rows(
            conn,
            "SELECT id FROM identity WHERE id IN ("
            "SELECT identity_id FROM identity_membership WHERE org_id = %(org)s "
            "UNION SELECT user_id FROM user_role WHERE org_id = %(org)s) ORDER BY id FOR UPDATE",
            {"org": org_id},
        )
    ]
    # Counted after the locks, so two tenants sharing a person see each other's result. Withdrawal
    # removes the memberships, so a held withdrawn tenant keeps its people through its record.
    shared = {
        r[0]
        for r in _rows(
            conn,
            "SELECT identity_id FROM identity_membership "
            "WHERE identity_id = ANY(%(people)s) AND org_id <> %(org)s "
            "UNION SELECT unnest(identity_ids) FROM tenant_withdrawal "
            "WHERE legal_hold_reason IS NOT NULL AND org_id <> %(org)s",
            {"people": everyone, "org": org_id},
        )
    }
    return everyone, [i for i in everyone if i not in shared]


def _retire_identities(
    conn: Connection, scope: Scope, everyone: list[UUID], sole: list[UUID], reason: str
) -> dict[str, dict[str, int]]:
    counts: dict[str, dict[str, int]] = {"deleted": {}, "deidentified": {}, "retained": {}}
    access = IdentityAuthorizationService.for_system(
        cast(IdentityAuthorizationConnection, conn), scope, reason
    )
    emails = [r[0] for r in _rows(conn, "SELECT email FROM identity WHERE id = ANY(%s)", (sole,))]
    hasher = build_argon2_hasher(Settings())
    assignments = ", ".join(f"{column} = {value}" for column, value in IDENTITY_COLUMNS.items())
    for identity_id in sole:
        # Replaced first, so the deactivation's audit row carries the placeholder address.
        conn.execute(
            sql.SQL(cast(Any, f"UPDATE identity SET {assignments} WHERE id = %(id)s")),
            {"id": identity_id, "password_hash": hasher.hash(secrets.token_urlsafe(32))},
        )
        access.deactivate_user(IdentityId(identity_id), by_membership=True)
        conn.execute(
            "UPDATE password_reset SET used_at = now() WHERE identity_id = %s AND used_at IS NULL",
            (identity_id,),
        )
    # One by one: the service keeps the global privileged-role count the MFA gate reads.
    grants = _rows(
        conn,
        "SELECT user_id, id FROM user_role WHERE org_id = %s ORDER BY user_id, id",
        (scope.org_id,),
    )
    for user_id, grant_id in grants:
        access.revoke_user_role(IdentityId(user_id), grant_id)
    counts["deidentified"]["identity"] = len(sole)
    counts["deleted"]["user_role"] = len(grants)
    counts["deleted"]["mfa_factor"] = conn.execute(
        "DELETE FROM mfa_factor WHERE identity_id = ANY(%s)", (sole,)
    ).rowcount
    for table in ("identity_external", "oidc_login"):
        counts["deleted"][table] = conn.execute(
            sql.SQL("DELETE FROM {} WHERE identity_id = ANY(%s)").format(sql.Identifier(table)),
            (sole,),
        ).rowcount
    for table in ("password_reset", "mfa_security_event", "session_security_event"):
        counts["retained"][table] = cast(
            int,
            _rows(
                conn,
                sql.SQL("SELECT count(*) FROM {} WHERE identity_id = ANY(%s)").format(
                    sql.Identifier(table)
                ),
                (everyone,),
            )[0][0],
        )
    # Its queued mail cascades with it, so a link the worker is sending right now refuses too.
    signups = _rows(
        conn,
        "SELECT id FROM signup_request WHERE lower(email) = ANY(%s) FOR UPDATE",
        ([str(e).lower() for e in emails],),
    )
    for (signup_id,) in signups:
        conn.execute("SELECT set_config('app.signup_id', %s, true)", (str(signup_id),))
        _refuse_claimed(
            _rows(
                conn,
                "DELETE FROM outbox WHERE signup_id = %s RETURNING state, locked_at",
                (signup_id,),
            )
        )
    counts["deleted"]["signup_request"] = conn.execute(
        "DELETE FROM signup_request WHERE id = ANY(%s)", ([row[0] for row in signups],)
    ).rowcount
    # P4: identity-scoped mail may carry a live reset link. RLS shows one identity at a time.
    mail = 0
    for identity_id in sole:
        conn.execute("SELECT set_config('app.identity_id', %s, true)", (str(identity_id),))
        gone = _rows(
            conn,
            "DELETE FROM outbox WHERE identity_id = %s RETURNING state, locked_at",
            (identity_id,),
        )
        _refuse_claimed(gone)
        mail += len(gone)
    counts["deleted"]["outbox (identity)"] = mail

    # A session a security event references cannot go (append-only, ON DELETE RESTRICT).
    target = "(s.org_id = %(org)s OR s.identity_id = ANY(%(sole)s))"
    params = {"org": scope.org_id, "sole": sole}
    counts["deleted"]["auth_session"] = conn.execute(
        sql.SQL(
            cast(
                Any,
                f"DELETE FROM auth_session s WHERE {target} "
                "AND NOT EXISTS (SELECT 1 FROM session_security_event e WHERE e.session_id = s.id) "
                "AND NOT EXISTS (SELECT 1 FROM mfa_security_event e WHERE e.session_id = s.id)",
            )
        ),
        params,
    ).rowcount
    conn.execute(
        sql.SQL(
            cast(
                Any,
                f"UPDATE auth_session s SET revoked_at = now() "
                f"WHERE {target} AND s.revoked_at IS NULL",
            )
        ),
        params,
    )
    counts["retained"]["auth_session"] = cast(
        int,
        _rows(
            conn,
            sql.SQL(cast(Any, f"SELECT count(*) FROM auth_session s WHERE {target}")),
            params,
        )[0][0],
    )
    return counts


def _refuse_claimed(mail: Sequence[tuple[object, object]]) -> None:
    if any(state in ("pending", "failed") and locked is not None for state, locked in mail):
        raise Refused("an email is being sent; retry in a few minutes")


def _pending_objects(conn: Connection, org_id: UUID) -> tuple[list[dict[str, str]], int]:
    """Object keys to delete (read before their rows go) and how many attachment objects stay."""
    versions = (
        "SELECT v.storage_key FROM attachment_version v JOIN attachment a "
        "ON a.org_id = v.org_id AND a.id = v.attachment_id "
        "WHERE v.org_id = %(org)s AND {} (a.document_type = ANY(%(kept)s)) ORDER BY 1"
    )
    params = {"org": org_id, "kept": list(KEPT_ATTACHMENTS)}
    pending = [
        {"kind": "attachment", "key": str(r[0])}
        for r in _rows(conn, sql.SQL(cast(Any, versions.format("NOT"))), params)
    ]
    for table in EXPORT_KEYS:
        pending += [
            {"kind": "export", "key": str(r[0])}
            for r in _rows(
                conn,
                sql.SQL(
                    "SELECT storage_key FROM {} WHERE org_id = %s AND storage_key IS NOT NULL"
                ).format(sql.Identifier(table)),
                (org_id,),
            )
        ]
    # Uploaded import source files are stored under the batch id; no column records the key.
    pending += [
        {"kind": "import", "key": str(r[0])}
        for r in _rows(conn, "SELECT id FROM import_batch WHERE org_id = %s", (org_id,))
    ]
    # Uploads cut off before their row was written (E30-S13 P1): nobody is left to purge them later.
    pending += [
        {"kind": "unfinished", "key": str(r[0])}
        for r in _rows(conn, "SELECT storage_key FROM pending_object WHERE org_id = %s", (org_id,))
    ]
    kept = len(_rows(conn, sql.SQL(cast(Any, versions.format(""))), params))
    return pending, kept


def _sweep(conn: Connection, org_id: UUID, counts: dict[str, dict[str, int]]) -> None:
    """De-identify and delete the tenant's rows, in the map's order."""
    for table, rule in RETENTION.items():
        if isinstance(rule, Deidentify):
            assignments = ", ".join(f"{c} = {v}" for c, v in rule.columns.items())
            query = sql.SQL("UPDATE {} SET " + cast(Any, assignments)).format(sql.Identifier(table))
            where = sql.SQL(cast(Any, f" WHERE org_id = %(org)s AND {rule.where}"))
            counts["deidentified"][table] = conn.execute(query + where, {"org": org_id}).rowcount
        elif rule == DELETE:
            returning = " RETURNING state, locked_at" if table in ("job", "outbox") else ""
            cursor = conn.execute(
                sql.SQL("DELETE FROM {} WHERE org_id = %s" + cast(Any, returning)).format(
                    sql.Identifier(table)
                ),
                (org_id,),
            )
            # P4: the delete itself takes the row lock, so a worker's claim cannot slip past.
            if table == "job":
                if any(state == "running" for state, _ in cursor.fetchall()):
                    raise Refused("a job is running; retry in a few minutes")
            elif table == "outbox":
                _refuse_claimed(cast(Any, cursor.fetchall()))
            counts["deleted"][table] = cursor.rowcount


def _audit_counts(conn: Connection, org_id: UUID) -> dict[str, int]:
    """Audit rows that stay, by table: the log and each month detached from it (E30-S13 P2)."""
    return {table: _count(conn, table, org_id) for table in audit_tables(conn)}


def _backup_expiry(deleted_at: datetime) -> str:
    return (deleted_at + timedelta(days=max(BACKUP_RETENTION_DAYS.values()))).date().isoformat()


def _delete(
    conn: Connection, scope: Scope, code: str, years: int, now: datetime, reason: str
) -> None:
    """Everything after the preconditions, in the caller's tenant transaction."""
    org_id = scope.org_id
    # First: while these rows are locked no worker can claim a queued export part, so every
    # stored object is listed below (E18-S13 P4). `_sweep` checks again.
    jobs = _rows(
        conn,
        "SELECT state FROM job WHERE org_id = %s AND state IN ('queued', 'running') "
        "ORDER BY id FOR UPDATE",
        (org_id,),
    )
    if any(state == "running" for (state,) in jobs):
        raise Refused("a job is running; retry in a few minutes")
    everyone, sole = _identities(conn, org_id)
    counts = _retire_identities(conn, scope, everyone, sole, reason)
    pending, kept_objects = _pending_objects(conn, org_id)
    _sweep(conn, org_id, counts)
    conn.execute(
        "UPDATE organization SET withdrawn_at = COALESCE(withdrawn_at, now()) WHERE id = %s",
        (org_id,),
    )
    # Before the counts: the certificate counts the rows that stay, this one included.
    _audit(conn, scope, "org.delete", reason=reason, after={"code": code})
    # P20: nothing may have landed behind the sweep.
    left = [
        table
        for table, rule in RETENTION.items()
        if rule in (DELETE, BY_SERVICE) and _count(conn, table, org_id)
    ]
    if left:
        raise Refused(f"rows appeared during the deletion: {', '.join(left)}")
    for table, rule in RETENTION.items():
        if (rule == RETAIN or isinstance(rule, Deidentify)) and table != "tenant_deletion":
            counts["retained"][table] = _count(conn, table, org_id)
    counts["retained"] |= _audit_counts(conn, org_id)
    counts["retained"]["purchase_order.recipients"] = _count(
        conn,
        "purchase_order",
        org_id,
        f"{PO_ISSUED} AND jsonb_array_length(recipients) > 0",
    )
    retain_until = cast(
        datetime,
        _rows(conn, "SELECT now() + make_interval(years => %s)", (years,))[0][0],
    )
    certificate = {
        "code": code,
        "org_id": str(org_id),
        "requested_at": _iso(now),
        "completed_at": None,
        "tables": counts,
        "append_only_retained": list(APPEND_ONLY),
        "objects": {
            "pending": pending,
            "deleted": {"attachment": 0, "export": 0, "import": 0, "unfinished": 0},
            "retained": {"attachment": kept_objects},
        },
        "retention_years": years,
        "retain_until": _iso(retain_until),
        "backup_retention_days": dict(BACKUP_RETENTION_DAYS),
        "backup_expiry_date": _backup_expiry(now),
    }
    conn.execute(
        "INSERT INTO tenant_deletion (org_id, code, deleted_at, retain_until, "
        "certificate, certificate_sha256) VALUES (%s, %s, %s, %s, %s, %s)",
        (org_id, code, now, retain_until, Jsonb(certificate), digest(certificate)),
    )


def delete(conn: Connection, org_code: str, reason: str) -> UUID:
    """The database half, one transaction. `resume` then removes the stored objects."""
    code = org_code.upper()
    if not reason.strip():
        raise Refused("a deletion needs a reason")
    with conn.transaction(), correlation_context(code):
        row = conn.execute(
            "SELECT org_id, suspended_at + make_interval(days => suspension_grace_days), "
            "legal_hold_reason, retention_years, now() FROM organization_code "
            "WHERE code = %s FOR UPDATE",
            (code,),
        ).fetchone()
        if row is None:
            raise Refused(f"no organization has code {code}")
        org_id, grace_end, held, years, now = cast(
            "tuple[UUID, datetime | None, str | None, int, datetime]", row
        )
        if held is not None:
            raise Refused("a legal hold is in place")
        if grace_end is None:
            raise Refused("the organization is not suspended")
        if grace_end + DRAIN_MARGIN > now:
            raise Refused(f"the grace period must have ended 10 minutes ago ({_iso(grace_end)})")
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, conn), scope):
            _delete(conn, scope, code, years, now, reason)
    return org_id


def delete_withdrawn(conn: Connection, org_id: UUID, reason: str) -> UUID:
    """`delete` for an organization that was withdrawn and so has no code row (E30-S04)."""
    if not reason.strip():
        raise Refused("a deletion needs a reason")
    with conn.transaction(), correlation_context(str(org_id)):
        code, years, held, people, withdrawn_at, now = _lock_withdrawn(conn, org_id)
        if held is not None:
            raise Refused("a legal hold is in place")
        if withdrawn_at + DRAIN_MARGIN > now:
            raise Refused(f"the withdrawal must be 10 minutes old ({_iso(withdrawn_at)})")
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, conn), scope):
            for table in BUSINESS_TABLES:
                if _count(conn, table, org_id):
                    raise Refused(f"the organization has business records: {table}")
            # Put back so the live path finds its people; `_sweep` removes the rows again before
            # the commit. Locked in id order first, so two deletions sharing a person queue.
            conn.execute(
                "INSERT INTO identity_membership (identity_id, org_id) "
                "SELECT id, %s FROM identity WHERE id = ANY(%s) ORDER BY id FOR UPDATE "
                "ON CONFLICT DO NOTHING",
                (org_id, people),
            )
            _delete(conn, scope, code, years, now, reason)
            conn.execute(
                "UPDATE tenant_withdrawal SET identity_ids = '{}' WHERE org_id = %s", (org_id,)
            )
    return org_id


def adopt(conn: Connection, org_id: UUID) -> None:
    """Record an organization withdrawn before `tenant_withdrawal` existed (E30-S04 P9)."""
    scope = Scope(org_id)
    params = {"org": org_id}
    with conn.transaction(), correlation_context(str(org_id)):
        with tenant_transaction(cast(RlsSession, conn), scope):
            found = _rows(
                conn,
                "SELECT withdrawn_at FROM organization WHERE id = %(org)s FOR UPDATE",
                params,
            )
            code = _rows(
                conn,
                "SELECT after->>'code' FROM audit_log WHERE org_id = %(org)s "
                "AND action = 'org.withdraw' ORDER BY id DESC LIMIT 1",
                params,
            )
            if not found or found[0][0] is None or not code:
                raise Refused(f"no withdrawn organization has id {org_id}")
            for table in ("tenant_withdrawal", "tenant_deletion"):
                if _count(conn, table, org_id):
                    raise Refused(f"the organization is already in {table}")
            years = _rows(
                conn,
                "SELECT (after->>'retention_years')::int FROM audit_log WHERE org_id = %(org)s "
                "AND action = 'org.retention_set' ORDER BY id DESC LIMIT 1",
                params,
            )
            people = _rows(
                conn,
                "SELECT id FROM identity WHERE id IN ("
                "SELECT user_id FROM user_role WHERE org_id = %(org)s "
                "UNION SELECT actor_id FROM audit_log "
                "WHERE org_id = %(org)s AND actor_kind = 'user' "
                "UNION SELECT (before->>'user_id')::uuid FROM audit_log "
                "WHERE org_id = %(org)s AND action = 'user_role.revoke') ORDER BY id",
                params,
            )
            conn.execute(
                "INSERT INTO tenant_withdrawal (org_id, code, withdrawn_at, retention_years, "
                "identity_ids) VALUES (%s, %s, %s, %s, %s)",
                (
                    org_id,
                    code[0][0],
                    found[0][0],
                    years[0][0] if years else 8,
                    [r[0] for r in people],
                ),
            )
            _audit(conn, scope, "org.withdrawal_adopted", after={"code": code[0][0]})


def resume(conn: Connection, storage: Storage, org_id: UUID) -> dict[str, object]:
    """Delete the pending objects, then complete the certificate. Safe to repeat until it has."""
    with conn.transaction(), correlation_context(str(org_id)):
        row = conn.execute(
            "SELECT certificate FROM tenant_deletion WHERE org_id = %s FOR UPDATE", (org_id,)
        ).fetchone()
        if row is None:
            raise Refused(f"no deleted organization {org_id}")
        certificate = cast("dict[str, Any]", row[0])
        if certificate["completed_at"] is not None:
            raise Refused("nothing is pending for this deletion")
        objects = certificate["objects"]
        for item in objects["pending"]:
            storage.delete(item["key"])
            objects["deleted"][item["kind"]] += 1
        objects["pending"] = []
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, conn), scope):
            certificate["completed_at"] = _iso(
                cast(datetime, _rows(conn, "SELECT clock_timestamp()")[0][0])
            )
            _audit(conn, scope, "org.delete_completed", after={"objects": objects["deleted"]})
            certificate["tables"]["retained"] |= _audit_counts(conn, org_id)
            conn.execute(
                "UPDATE tenant_deletion SET certificate = %s, certificate_sha256 = %s "
                "WHERE org_id = %s",
                (Jsonb(certificate), digest(certificate), org_id),
            )
    return certificate


def certificates(
    conn: Connection, org_code: str, org_id: UUID | None = None
) -> tuple[dict[str, object], list[UUID]]:
    """({certificate, sha256}, the other org_ids under this code), newest unless `org_id`."""
    code = org_code.upper()
    with conn.transaction(), correlation_context(code):
        rows = _rows(
            conn,
            "SELECT org_id, certificate, certificate_sha256 FROM tenant_deletion "
            "WHERE code = %s ORDER BY deleted_at DESC",
            (code,),
        )
        chosen = next((r for r in rows if org_id is None or r[0] == org_id), None)
        if chosen is None:
            raise Refused(f"no deletion certificate for {code}")
        scope = Scope(chosen[0])
        with tenant_transaction(cast(RlsSession, conn), scope):
            _audit(conn, scope, "org.certificate_read")
    return (
        {"certificate": chosen[1], "sha256": chosen[2]},
        [r[0] for r in rows if r[0] != chosen[0]],
    )


def main(argv: Sequence[str] | None = None, storage: Storage | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    parsers = {
        name: commands.add_parser(name)
        for name in (
            "hold",
            "release",
            "set-retention",
            "delete",
            "resume",
            "certificate",
            "adopt",
        )
    }
    for name in ("hold", "release", "set-retention", "delete"):
        address = parsers[name].add_mutually_exclusive_group(required=True)
        address.add_argument("--org-code")
        address.add_argument("--org-id", type=UUID)
    parsers["certificate"].add_argument("--org-code", required=True)
    for name in ("hold", "delete"):
        parsers[name].add_argument("--reason", required=True)
    parsers["set-retention"].add_argument("--years", type=int, required=True)
    parsers["delete"].add_argument("--confirm", required=True)
    for name in ("resume", "adopt"):
        parsers[name].add_argument("--org-id", type=UUID, required=True)
    parsers["certificate"].add_argument("--org-id", type=UUID)
    args = parser.parse_args(argv)
    settings = Settings()
    if settings.database_url is None:
        print("Configure DATABASE_URL before running a deletion command.", file=sys.stderr)
        return 2
    deleted: UUID | None = None
    try:
        with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as conn:
            if args.command == "hold":
                hold(conn, args.org_code, args.reason, args.org_id)
            elif args.command == "release":
                release(conn, args.org_code, args.org_id)
            elif args.command == "set-retention":
                set_retention(conn, args.org_code, args.years, args.org_id)
            elif args.command == "adopt":
                adopt(conn, args.org_id)
            elif args.command == "certificate":
                found, others = certificates(conn, args.org_code, args.org_id)
                print(json.dumps(found))
                for other in others:
                    print(f"Also deleted under this code: {other}", file=sys.stderr)
            else:
                if args.command == "delete":
                    target = args.org_code or str(args.org_id)
                    if args.confirm != target:
                        flag = "--org-code" if args.org_code else "--org-id"
                        raise Refused(f"--confirm must repeat {flag} exactly")
                    if args.org_code:
                        row = conn.execute(
                            "SELECT org_id FROM organization_code WHERE code = %s",
                            (args.org_code.upper(),),
                        ).fetchone()
                        if row is not None:
                            print(f"org_id: {row[0]}", file=sys.stderr)
                    # Built first: bad storage settings must fail before anything is deleted.
                    storage = storage or create_storage(settings)
                    deleted = org_id = (
                        delete(conn, args.org_code, args.reason)
                        if args.org_code
                        else delete_withdrawn(conn, args.org_id, args.reason)
                    )
                else:
                    org_id = args.org_id
                certificate = resume(conn, storage or create_storage(settings), org_id)
                print(json.dumps({"certificate": certificate, "sha256": digest(certificate)}))
    except Refused as exc:
        print(f"Refused: {exc}. Nothing was changed.", file=sys.stderr)
        return 3
    except Exception as exc:
        # The type only: a driver or storage message may echo row contents.
        hint = f" The data is deleted; resume with --org-id {deleted}." if deleted else ""
        print(f"Failed: {type(exc).__name__}.{hint}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
