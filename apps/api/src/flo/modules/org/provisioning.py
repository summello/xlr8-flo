"""Operator-only tenant withdrawal: a tombstone, allowed only before first business use."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import cast
from uuid import UUID

import psycopg
from psycopg import sql

from flo.kernel.audit import ActorKind, AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.identity import IdentityId
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    IdentityAuthorizationService,
)

# TEN-002 / E18-S01 P3: "first business transaction" is any row for the org in these tables.
# Setup data (master data, roles, grants, org units, settings, sessions, audit) is not business.
# ponytail: a hand list; a new transactional module must add its table here. Upgrade path: an
# `org_first_business_at` stamp written by each module's first insert.
BUSINESS_TABLES = (
    "project",
    "requisition",
    "rfq",
    "purchase_order",
    "ledger_entry",
    "vendor",
    "fixed_asset",
    "import_batch",
    "stock_movement",
    "stock_count",
    "budget_change_request",
    "approval_instance",
    "pending_object",  # an upload whose object nothing could purge once the code row is gone
)


class WithdrawExports(Exception):
    """An export of this tenant is stored or being made."""


class WithdrawRefused(Exception):
    """The tenant has business records; `table` names the first one found."""

    def __init__(self, table: str) -> None:
        super().__init__(table)
        self.table = table


class WithdrawHeld(Exception):
    """The tenant is under a legal hold."""


class WithdrawBusy(Exception):
    """A running job or a claimed outbox row is in flight."""


class TenantNotFound(Exception):
    """No organization carries this code."""


def withdraw(conn: psycopg.Connection[tuple[object, ...]], *, org_code: str) -> UUID:
    """Withdraw one tenant in one transaction; refuse (changing nothing) once it has been used."""
    code = org_code.upper()
    with conn.transaction(), correlation_context(code):
        row = conn.execute(
            "SELECT org_id, legal_hold_reason FROM organization_code WHERE code = %s FOR UPDATE",
            (code,),
        ).fetchone()
        if row is None:
            raise TenantNotFound
        if row[1] is not None:
            raise WithdrawHeld
        org_id = cast(UUID, row[0])
        scope = Scope(org_id)
        # Creators insert without touching the code registry; SHARE conflicts with their
        # ROW EXCLUSIVE, so a committed business row is always seen below.
        # ponytail: blocks inserts into these tables for every tenant while a withdrawal runs
        # (milliseconds, rare operator command); upgrade to a per-tenant lock row if it gets
        # frequent.
        for table in BUSINESS_TABLES:
            conn.execute(sql.SQL("LOCK TABLE {} IN SHARE MODE").format(sql.Identifier(table)))
        with tenant_transaction(cast(RlsSession, conn), scope):
            for table in BUSINESS_TABLES:
                hit = conn.execute(
                    sql.SQL("SELECT 1 FROM {} WHERE org_id = %s LIMIT 1").format(
                        sql.Identifier(table)
                    ),
                    (org_id,),
                ).fetchone()
                if hit is not None:
                    raise WithdrawRefused(table)
            jobs = conn.execute(
                "SELECT id, state FROM job WHERE org_id = %s "
                "AND state IN ('queued','running') FOR UPDATE",
                (org_id,),
            ).fetchall()
            mail = conn.execute(
                "SELECT id, locked_at FROM outbox WHERE org_id = %s "
                "AND state IN ('pending','failed') FOR UPDATE",
                (org_id,),
            ).fetchall()
            if any(r[1] == "running" for r in jobs) or any(r[1] is not None for r in mail):
                raise WithdrawBusy
            # The purge finds an organization through the rows removed below, so a stored export
            # would stay in the bucket for good (E18-S13 P5). Read after the jobs are locked.
            exports = conn.execute(
                "SELECT 1 FROM tenant_export WHERE org_id = %(org)s "
                "AND status IN ('queued', 'running') "
                "UNION ALL SELECT 1 FROM report_export WHERE org_id = %(org)s "
                "AND status IN ('queued', 'running') "
                "UNION ALL SELECT 1 FROM tenant_export_part WHERE org_id = %(org)s "
                "AND storage_key IS NOT NULL "
                "UNION ALL SELECT 1 FROM report_export WHERE org_id = %(org)s "
                "AND storage_key IS NOT NULL LIMIT 1",
                {"org": org_id},
            ).fetchone()
            if exports is not None:
                raise WithdrawExports
            conn.execute(
                "UPDATE auth_session SET revoked_at = now() "
                "WHERE org_id = %s AND revoked_at IS NULL",
                (org_id,),
            )
            conn.execute("DELETE FROM invitation_token WHERE org_id = %s", (org_id,))
            conn.execute("DELETE FROM assistant_connection WHERE org_id = %s", (org_id,))
            dead_jobs = conn.execute(
                "UPDATE job SET state = 'dead', last_error = 'tenant withdrawn', "
                "finished_at = now() WHERE org_id = %s AND state = 'queued'",
                (org_id,),
            ).rowcount
            dead_mail = conn.execute(
                "UPDATE outbox SET state = 'dead', last_error = 'tenant withdrawn' "
                "WHERE org_id = %s AND state IN ('pending','failed') AND locked_at IS NULL",
                (org_id,),
            ).rowcount
            # Kept for a later deletion (E30-S04): the code row and memberships go below.
            conn.execute(
                "INSERT INTO tenant_withdrawal (org_id, code, withdrawn_at, retention_years, "
                "identity_ids) SELECT org_id, code, now(), retention_years, ARRAY("
                "SELECT identity_id FROM identity_membership WHERE org_id = %(org)s "
                "UNION SELECT user_id FROM user_role WHERE org_id = %(org)s ORDER BY 1) "
                "FROM organization_code WHERE org_id = %(org)s",
                {"org": org_id},
            )
            # One by one: the service keeps the global privileged-role count the MFA gate reads.
            access = IdentityAuthorizationService.for_system(
                cast(IdentityAuthorizationConnection, conn), scope, "tenant withdrawn"
            )
            grants = conn.execute(
                "SELECT user_id, id FROM user_role WHERE org_id = %s ORDER BY user_id, id",
                (org_id,),
            ).fetchall()
            for user_id, grant_id in grants:
                access.revoke_user_role(IdentityId(cast(UUID, user_id)), cast(UUID, grant_id))
            conn.execute("DELETE FROM identity_membership WHERE org_id = %s", (org_id,))
            conn.execute("UPDATE organization SET withdrawn_at = now() WHERE id = %s", (org_id,))
            conn.execute("DELETE FROM organization_code WHERE code = %s", (code,))
            audit_event(
                cast(AuditConnection, conn),
                scope,
                actor=AuditActor(ActorKind.SYSTEM),
                action="org.withdraw",
                target_type="organization",
                target_id=org_id,
                outcome=Outcome.SUCCESS,
                after={"code": code, "jobs": dead_jobs, "outbox": dead_mail},
            )
        return org_id


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=["withdraw"])
    parser.add_argument("--org-code", required=True)
    parser.add_argument("--confirm", required=True)
    args = parser.parse_args(argv)
    if args.confirm != args.org_code:
        print("--confirm must repeat --org-code exactly; nothing was changed.", file=sys.stderr)
        return 2
    code = args.org_code.upper()
    try:
        settings = Settings()
        if settings.database_url is None:
            print("Configure DATABASE_URL before running withdraw.", file=sys.stderr)
            return 2
        with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as conn:
            org_id = withdraw(conn, org_code=code)
        print(f"Withdrawn: {code} ({org_id}). The code is free to reuse.")
        return 0
    except WithdrawRefused as exc:
        print(
            f"Refused: {code} has business records ({exc.table}). "
            "Withdrawal is only possible before first use.",
            file=sys.stderr,
        )
        return 3
    except WithdrawExports:
        print(
            f"Refused: {code} has a data or report export. Exports are removed after 7 days: "
            "retry then, or suspend and delete the organization.",
            file=sys.stderr,
        )
        return 3
    except WithdrawHeld:
        print(f"Refused: {code} has a legal hold. Release it first.", file=sys.stderr)
        return 3
    except TenantNotFound:
        print(f"Not found: no organization has code {code}.", file=sys.stderr)
        return 4
    except WithdrawBusy:
        print(f"Busy: {code} has work in progress. Retry in a few minutes.", file=sys.stderr)
        return 5
    except psycopg.Error:
        print("Withdrawal failed; nothing was changed.", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
