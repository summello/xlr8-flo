"""Public module boundary for transactional ledger consumers."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal
from typing import cast
from uuid import UUID

import psycopg
from pydantic import BaseModel, JsonValue

from flo.kernel import setting_guards
from flo.kernel.authz import GrantedScopes, granted_params, granted_rows
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget import funding_policy, pool
from flo.modules.budget.actuals import ManualActualAdapter as ManualActualAdapter
from flo.modules.budget.actuals import create_manual_actual as create_manual_actual
from flo.modules.budget.actuals import get_manual_actual as get_manual_actual
from flo.modules.budget.actuals import manual_actual_target as manual_actual_target
from flo.modules.budget.actuals import reverse_manual_actual as reverse_manual_actual
from flo.modules.budget.actuals import sealed as sealed
from flo.modules.budget.aggregate import abandoned
from flo.modules.budget.aggregate import aggregate_balance as aggregate_balance
from flo.modules.budget.aggregate import live as live
from flo.modules.budget.change_requests import delete_request as delete_request
from flo.modules.budget.change_requests import get_request as get_request
from flo.modules.budget.change_requests import request_by_key as request_by_key
from flo.modules.budget.change_requests import request_change as request_change
from flo.modules.budget.ledger import ENTRY_FIELDS, LedgerRepository, invalid, read_entry
from flo.modules.budget.ledger import (
    InsufficientBudget as InsufficientBudget,
)
from flo.modules.budget.ledger import (
    get_balance as get_balance,
)
from flo.modules.budget.ledger import (
    post_entry as post_entry,
)
from flo.modules.budget.models import LedgerType
from flo.modules.budget.pool import fund as fund_pool
from flo.modules.budget.pool import read as read_pool
from flo.modules.budget.postings import CONSUMED_BY_ACTUAL as CONSUMED_BY_ACTUAL
from flo.modules.budget.postings import commit as commit
from flo.modules.budget.postings import record_actual as record_actual
from flo.modules.budget.postings import release_commitment as release_commitment
from flo.modules.budget.postings import reverse_entry as reverse_entry
from flo.modules.budget.queries import Period as Period
from flo.modules.budget.queries import balance_query as balance_query
from flo.modules.budget.queries import bounds as bounds
from flo.modules.budget.queries import consumption_ratio as consumption_ratio
from flo.modules.budget.queries import ledger_query as ledger_query
from flo.modules.budget.reservations import (
    release_reservation as release_reservation,
)
from flo.modules.budget.reservations import (
    reserve as reserve,
)

# The module boundary (AGENTS.md 3.3): other modules import these from here, never from
# ledger, postings, reservations, transfers or queries directly.
from flo.modules.budget.schemas import (
    AdjustmentCreate,
    AllocationCreate,
    AllocationResult,
    BalanceRead,
    LedgerEntryRead,
    ReservationState,
)
from flo.modules.budget.transfers import post_legs as post_legs
from flo.modules.budget.transfers import transfer as transfer
from flo.modules.org.service import OrgService
from flo.modules.projects.service import ProjectService

__all__ = [
    "ManualActualAdapter",
    "create_manual_actual",
    "fund_pool",
    "read_pool",
    "get_manual_actual",
    "manual_actual_target",
    "reverse_manual_actual",
    "sealed",
    "delete_request",
    "get_request",
    "request_by_key",
    "request_change",
    "ReservationState",
    "reservation_remaining",
    "InsufficientBudget",
    "adjust",
    "aggregate_balance",
    "allocate",
    "balance_query",
    "bounds",
    "budget_summary",
    "commit",
    "DailyMovement",
    "daily_movements",
    "ledger_entry_count",
    "ledger_watermark",
    "LEDGER_WATERMARK_SQL",
    "project_rollup_key",
    "entries_for_source",
    "entry_by_idempotency_key",
    "get_balance",
    "ledger_query",
    "live",
    "lock_balance",
    "post_entry",
    "post_legs",
    "record_actual",
    "release_commitment",
    "CONSUMED_BY_ACTUAL",
    "Period",
    "consumption_ratio",
    "release_reservation",
    "reserve",
    "reverse_entry",
    "transfer",
    "unreconciled_count",
]


def _manual_entry(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    body: AdjustmentCreate,
    actor_id: UUID,
    idempotency_key: str,
    entry_type: LedgerType,
) -> AllocationResult:
    with tenant_transaction(cast(RlsSession, conn), scope):
        project = ProjectService(conn, scope).get(project_id)
        repo = LedgerRepository(conn, scope)
        pooled = pool.lock_if_enforced(conn, scope, body.currency)
        repo.balance(project_id, lock=True)
        prior_entry = repo.entry("idempotency_key = %(key)s", {"key": idempotency_key})
        if (
            prior_entry is None
            and OrgService(conn, scope)
            .effective_setting(project.bu_id, "budget.evidence_required")
            .value
            is True
            and body.evidence_ref is None
        ):
            raise invalid(
                "Supporting evidence is required. Supply an evidence reference.",
                field="evidence_ref",
            )
        entry = post_entry(
            conn,
            scope,
            project_id=project_id,
            entry_type=entry_type,
            amount=body.amount,
            currency=body.currency,
            source_type="manual",
            source_id=None,
            effective_date=body.effective_date,
            actor_id=actor_id,
            department_code=project.department_code,
            ledger_account_code=project.ledger_account_code,
            idempotency_key=idempotency_key,
            reason=body.reason,
        )
        # A replayed key moved the pool when it first posted (or predates the pool).
        if pooled and prior_entry is None:
            pool.move(conn, scope, entry, body.evidence_ref)
        existing = repo.execute(
            "SELECT ref FROM ledger_evidence WHERE org_id = %(org_id)s AND entry_id = %(id)s",
            {"id": entry.id},
        ).fetchone()
        if prior_entry is not None and (existing[0] if existing else None) != body.evidence_ref:
            raise ProblemError(
                ErrorCode.IDEMPOTENCY_KEY_REUSED,
                detail=(
                    "This key already carries other evidence. Use a new key for changed content."
                ),
                checks={"problem": "idempotency_conflict"},
            )
        if body.evidence_ref is not None and existing is None:
            repo.execute(
                "INSERT INTO ledger_evidence(entry_id, org_id, ref) "
                "VALUES (%(id)s, %(org_id)s, %(ref)s)",
                {"id": entry.id, "ref": body.evidence_ref},
            )
        return AllocationResult(
            entries=[LedgerEntryRead(**asdict(entry))], balance=get_balance(conn, scope, project_id)
        )


def allocate(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    body: AllocationCreate,
    actor_id: UUID,
    idempotency_key: str,
    *,
    permitted_at: Callable[[UUID], bool] | None = None,
) -> AllocationResult:
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = LedgerRepository(conn, scope)
        # Serialize policy changes against the first funding command.
        repo.lock_organization()
        project = ProjectService(conn, scope).get(project_id)
        plan = funding_policy.plan_allocation(
            project, body.amount, funding_policy.mode_for(conn, scope, project)
        )
        if isinstance(plan, funding_policy.Direct):
            return _manual_entry(
                conn, scope, project_id, body, actor_id, idempotency_key, LedgerType.ALLOCATION
            )
        if permitted_at is None or not permitted_at(plan.parent_id):
            raise ProblemError(
                ErrorCode.FORBIDDEN,
                detail=f"Funding requires budget.allocate on parent project {plan.parent_id}.",
            )
        for node_id in sorted((plan.parent_id, project_id)):
            if repo.balance(node_id, lock=True) is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
        parent = ProjectService(conn, scope).get(plan.parent_id)
        project = ProjectService(conn, scope).get(project_id)
        prior = repo.entry("idempotency_key=%(key)s", {"key": idempotency_key + ":out"})
        if prior is None:
            if parent.currency != project.currency:
                raise ProblemError(
                    ErrorCode.CONFLICT,
                    detail="Parent and child currencies differ. Use matching currencies.",
                    checks={"problem": "currency_mismatch"},
                )
            if body.evidence_ref is None and any(
                OrgService(conn, scope).effective_setting(p.bu_id, "budget.evidence_required").value
                is True
                for p in (parent, project)
            ):
                raise invalid(
                    "Supporting evidence is required. Supply an evidence reference.",
                    field="evidence_ref",
                )
        result = post_legs(
            conn,
            scope,
            body,
            actor_id,
            idempotency_key,
            [(parent, -body.amount, ":out"), (project, body.amount, ":in")],
            allow_negative=False,
            poster=post_entry,
        )
        return AllocationResult(
            entries=result.entries, balance=get_balance(conn, scope, project_id)
        )


def adjust(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    body: AdjustmentCreate,
    actor_id: UUID,
    idempotency_key: str,
) -> AllocationResult:
    return _manual_entry(
        conn, scope, project_id, body, actor_id, idempotency_key, LedgerType.ADJUSTMENT
    )


def _funding_mode_guard(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    unit_id: UUID | None,
    value: JsonValue | None,
) -> None:
    repo = LedgerRepository(conn, scope)
    # Organization-only installations have no funded projects yet.
    if repo.execute("SELECT to_regclass('ledger_entry')").fetchone() == (None,):
        return
    row = repo.execute(
        "WITH RECURSIVE units AS (SELECT id FROM org_unit WHERE org_id=%(org_id)s "
        "AND (%(unit)s::uuid IS NULL OR id=%(unit)s) UNION "
        "SELECT u.id FROM org_unit u JOIN units a ON u.parent_id=a.id "
        "WHERE u.org_id=%(org_id)s) SELECT 1 FROM ledger_entry e "
        "JOIN project p ON p.id=e.project_id AND p.org_id=e.org_id "
        "JOIN project root ON root.id=p.root_id AND root.org_id=p.org_id "
        "WHERE e.org_id=%(org_id)s AND (p.bu_id IN (SELECT id FROM units) "
        "OR root.bu_id IN (SELECT id FROM units)) LIMIT 1",
        {"unit": unit_id},
    ).fetchone()
    has_requests = repo.execute("SELECT to_regclass('budget_change_request')").fetchone() != (None,)
    pending = (
        None
        if row or not has_requests
        else repo.execute(
            "WITH RECURSIVE units AS (SELECT id FROM org_unit WHERE org_id=%(org_id)s "
            "AND (%(unit)s::uuid IS NULL OR id=%(unit)s) UNION "
            "SELECT u.id FROM org_unit u JOIN units a ON u.parent_id=a.id "
            "WHERE u.org_id=%(org_id)s) SELECT 1 FROM budget_change_request r "
            "JOIN project p ON p.id=r.project_id AND p.org_id=r.org_id "
            "JOIN project root ON root.id=p.root_id AND root.org_id=p.org_id "
            "WHERE r.org_id=%(org_id)s AND r.kind='allocation' AND r.status='pending' "
            "AND (p.bu_id IN (SELECT id FROM units) OR root.bu_id IN (SELECT id FROM units)) "
            "LIMIT 1",
            {"unit": unit_id},
        ).fetchone()
    )
    if row or pending:
        raise ProblemError(
            ErrorCode.CONFLICT,
            detail="Ledger entries and pending allocation requests lock the funding mode. "
            "Keep the current mode.",
            checks={"problem": "funding_mode_locked"},
        )


setting_guards.register("funding_mode", _funding_mode_guard)


class SummaryCurrency(BaseModel):
    currency: str
    allocated: str
    reserved: str
    committed: str
    actual: str
    available: str


class AbandonedCurrency(BaseModel):
    currency: str
    allocated: str
    reserved: str
    committed: str
    actual: str


class BudgetSummary(BaseModel):
    totals: list[SummaryCurrency]
    # Abandoned projects and everything under them, kept out of `totals` (D-75, D-M2-22).
    abandoned: list[AbandonedCurrency] = []


_ENTRY_COUNT = "SELECT count(*) FROM ledger_entry WHERE org_id=%(org_id)s"
# ponytail: hashes every project per status read; keep a project version counter past 50 ms.
_ROLLUP_KEY = (
    "SELECT md5(coalesce(string_agg(p.id::text || ':' || root.bu_id::text || ':' || "
    f"{abandoned('p')}::text, ',' ORDER BY p.id), '')) FROM project p "
    "JOIN project root ON root.id=p.root_id AND root.org_id=p.org_id WHERE p.org_id=%(org_id)s"
)
# One row: (ledger_entries, project_key). A reader that must compare both against stored rows
# embeds this in its own statement (parameter %(org_id)s), so all of it comes from one snapshot.
LEDGER_WATERMARK_SQL = f"SELECT ({_ENTRY_COUNT}) AS ledger_entries, ({_ROLLUP_KEY}) AS project_key"


@dataclass(frozen=True)
class DailyMovement:
    project_id: UUID
    unit_id: UUID
    abandoned: bool
    currency: str
    bucket: str
    effective_date: date
    amount: Decimal
    entries: int


def daily_movements(
    conn: psycopg.Connection[tuple[object, ...]], scope: Scope
) -> list[DailyMovement]:
    """Every ledger movement per project, bucket and day: the input to reporting summaries."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        rows = (
            LedgerRepository(conn, scope)
            .execute(
                f"SELECT e.project_id, root.bu_id, {abandoned('p')}, e.currency, e.bucket::text, "
                "e.effective_date, SUM(e.amount), count(*) FROM ledger_entry e "
                "JOIN project p ON p.id=e.project_id AND p.org_id=e.org_id "
                "JOIN project root ON root.id=p.root_id AND root.org_id=p.org_id "
                "WHERE e.org_id=%(org_id)s "
                "GROUP BY e.project_id, root.bu_id, 3, e.currency, e.bucket, e.effective_date"
            )
            .fetchall()
        )
        return [
            DailyMovement(*cast(tuple[UUID, UUID, bool, str, str, date, Decimal, int], r))
            for r in rows
        ]


def unreconciled_count(
    conn: psycopg.Connection[tuple[object, ...]], scope: Scope, now: datetime
) -> int:
    """Drift rows of the latest reconcile run, at least 1, when it drifted, failed or is over
    48 hours old; 0 when healthy or never run. Reads the run record only, never repairs."""
    row = (
        LedgerRepository(conn, scope)
        .execute(
            "SELECT status, drift_rows, started_at FROM reconcile_run WHERE org_id = %(org_id)s "
            "ORDER BY started_at DESC, id DESC LIMIT 1"
        )
        .fetchone()
    )
    if row is None or (row[0] == "ok" and cast(datetime, row[2]) >= now - timedelta(hours=48)):
        return 0
    return max(cast(int, row[1]), 1)


def ledger_entry_count(conn: psycopg.Connection[tuple[object, ...]], scope: Scope) -> int:
    # ponytail: full count per status read; use an xid8 snapshot watermark if it exceeds 100 ms.
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = LedgerRepository(conn, scope).execute(_ENTRY_COUNT).fetchone()
        assert row is not None
        return cast(int, row[0])


def project_rollup_key(conn: psycopg.Connection[tuple[object, ...]], scope: Scope) -> str:
    """Changes whenever any project's unit or abandoned flag changes (no ledger entry needed)."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = LedgerRepository(conn, scope).execute(_ROLLUP_KEY).fetchone()
        assert row is not None
        return cast(str, row[0])


def ledger_watermark(conn: psycopg.Connection[tuple[object, ...]], scope: Scope) -> tuple[int, str]:
    """Entry count and rollup key from one statement snapshot, even under READ COMMITTED."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = LedgerRepository(conn, scope).execute(LEDGER_WATERMARK_SQL).fetchone()
        assert row is not None
        return cast(int, row[0]), cast(str, row[1])


def budget_summary(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    unit_id: UUID | None = None,
    *,
    granted: GrantedScopes,
) -> BudgetSummary:
    """One statement over the unit's granted projects, keeping currencies separate."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        if unit_id is not None:
            OrgService(conn, scope).get_unit(unit_id)
        rows = (
            LedgerRepository(conn, scope)
            .execute(
                f"SELECT p.currency, {abandoned('p')} AS abandoned, "
                "COALESCE(sum(b.allocated),0)::text, "
                "COALESCE(sum(b.reserved),0)::text, COALESCE(sum(b.committed),0)::text, "
                "COALESCE(sum(b.actual),0)::text, COALESCE(sum(b.available),0)::text "
                "FROM project p JOIN project root ON root.id=p.root_id AND root.org_id=p.org_id "
                "LEFT JOIN project_balance b "
                "ON b.project_id=p.id AND b.org_id=p.org_id "
                "WHERE p.org_id=%(org_id)s "
                "AND (%(unit)s::uuid IS NULL OR root.bu_id=%(unit)s) "
                f"AND {granted_rows('p.id')} "
                "GROUP BY p.currency, 2 ORDER BY p.currency",
                {"unit": unit_id, **granted_params(granted)},
            )
            .fetchall()
        )
        fields = (
            "currency",
            "abandoned",
            "allocated",
            "reserved",
            "committed",
            "actual",
            "available",
        )
        read = [dict(zip(fields, row, strict=True)) for row in rows]
        return BudgetSummary(
            totals=[SummaryCurrency.model_validate(r) for r in read if not r["abandoned"]],
            # A cancelled requisition abandons a sub-project whose funds went back: nothing to show.
            abandoned=[
                AbandonedCurrency.model_validate(r)
                for r in read
                if r["abandoned"] and any(Decimal(cast(str, r[b])) for b in fields[2:6])
            ],
        )


def entry_by_idempotency_key(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, key: str
) -> LedgerEntryRead | None:
    """Resolve the recipient credit in direct and roll-down allocations."""
    with tenant_transaction(cast(RlsSession, connection), scope):
        entry = LedgerRepository(connection, scope).entry(
            "idempotency_key IN (%(key)s, %(key)s || ':in') "
            "ORDER BY (idempotency_key = %(key)s) DESC LIMIT 1",
            {"key": key},
        )
        return LedgerEntryRead(**asdict(entry)) if entry else None


def entries_for_source(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    source_type: str,
    source_id: UUID,
) -> list[LedgerEntryRead]:
    """Every entry a source document posted, oldest first (the ledger_source index)."""
    with tenant_transaction(cast(RlsSession, connection), scope):
        rows = (
            LedgerRepository(connection, scope)
            .execute(
                f"SELECT {', '.join(ENTRY_FIELDS)} FROM ledger_entry "
                "WHERE org_id=%(org_id)s AND source_type=%(type)s AND source_id=%(id)s "
                "ORDER BY posted_at,id",
                {"type": source_type, "id": source_id},
            )
            .fetchall()
        )
        return [LedgerEntryRead(**asdict(read_entry(row))) for row in rows]


def lock_balance(
    conn: psycopg.Connection[tuple[object, ...]], scope: Scope, project_id: UUID
) -> BalanceRead:
    """Lock funding in the caller's transaction before validation or posting."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        balance = LedgerRepository(conn, scope).balance(project_id, lock=True)
        if balance is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return balance


def reservation_remaining(
    conn: psycopg.Connection[tuple[object, ...]], scope: Scope, reservation_entry_id: int
) -> ReservationState:
    """Read one scoped reservation and its live remainder, including released rounds."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        row = (
            LedgerRepository(conn, scope)
            .execute(
                "SELECT e.project_id,e.amount,v.remaining,e.currency,e.department_code,"
                "e.ledger_account_code FROM ledger_entry e "
                "JOIN reservation_remaining v ON v.org_id=e.org_id AND v.reservation_entry_id=e.id "
                "WHERE e.org_id=%(org_id)s AND e.id=%(id)s AND e.entry_type='reservation'",
                {"id": reservation_entry_id},
            )
            .fetchone()
        )
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return ReservationState(
            cast(UUID, row[0]),
            cast(Decimal, row[1]),
            cast(Decimal, row[2]),
            str(row[3]),
            str(row[4]),
            str(row[5]),
        )
