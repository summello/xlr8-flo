"""The organisation budget pool: what allocations and adjustments draw from (E30-S01).

One pool per organization and currency. Only direct allocations and adjustments (and their
reversals) create or destroy budget, so only they move it; transfers, parent funding,
reservations and actuals never do. Undoing an entry from before the pool leaves it alone, but
cutting a project's budget always returns the money, however old that budget is. Lock order:
organization row, pool balance row, project balance row(s). Off (`budget.pool_enforced`, the
default) nothing here writes a row.
"""

from decimal import Decimal
from typing import cast
from uuid import UUID

import psycopg
from pydantic import JsonValue

from flo.kernel import setting_guards
from flo.kernel.audit import ActorKind, AuditActor, AuditWriter, Outcome
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.errors import ErrorCode, ProblemError, conflict
from flo.kernel.money import quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.budget.ledger import LedgerRepository, invalid
from flo.modules.budget.models import LedgerEntry
from flo.modules.budget.schemas import (
    PoolBalanceRead,
    PoolEntryRead,
    PoolFundingCreate,
    PoolRead,
)

ENFORCED = "budget.pool_enforced"
_ENTRY_FIELDS = tuple(PoolEntryRead.model_fields)


def _org_setting(repo: LedgerRepository, key: str) -> object:
    """The organization-wide value: the pool has no unit to resolve an override for."""
    row = repo.execute(
        "SELECT value FROM org_setting WHERE org_id=%(org_id)s AND unit_id IS NULL AND key=%(key)s",
        {"key": key},
    ).fetchone()
    return row[0] if row else None


def _lock_balance(repo: LedgerRepository, currency: str) -> Decimal:
    """Lock the pool row, creating it at zero, and return what is available."""
    repo.execute(
        "INSERT INTO org_pool_balance(org_id,currency) VALUES(%(org_id)s,%(currency)s) "
        "ON CONFLICT (org_id,currency) DO NOTHING",
        {"currency": currency},
    )
    row = repo.execute(
        "SELECT available FROM org_pool_balance WHERE org_id=%(org_id)s "
        "AND currency=%(currency)s FOR UPDATE",
        {"currency": currency},
    ).fetchone()
    assert row is not None
    return cast(Decimal, row[0])


def lock_if_enforced(
    conn: psycopg.Connection[tuple[object, ...]], scope: Scope, currency: str
) -> bool:
    """Take the organization and pool locks, before any project balance lock.

    The share lock, which the ledger row's foreign key takes anyway, holds off a change to the
    setting (FOR UPDATE) from the moment it is read; with the pool off nothing waits longer.
    """
    repo = LedgerRepository(conn, scope)
    repo.execute("SELECT id FROM organization WHERE id=%(org_id)s FOR KEY SHARE")
    if _org_setting(repo, ENFORCED) is not True:
        return False
    repo.lock_organization()
    _lock_balance(repo, currency)
    return True


def lock_if_moved(
    conn: psycopg.Connection[tuple[object, ...]], scope: Scope, entry_id: int
) -> bool:
    """The same locks for reversing a ledger entry, only if that entry moved the pool.

    Budget from before the pool was turned on is outside it, so its reversal is too. The setting
    needs no lock here: once an entry has moved the pool it can no longer be turned off.
    """
    repo = LedgerRepository(conn, scope)
    if _org_setting(repo, ENFORCED) is not True:
        return False
    row = repo.execute(
        "SELECT currency FROM org_pool_entry WHERE org_id=%(org_id)s AND ledger_entry_id=%(id)s",
        {"id": entry_id},
    ).fetchone()
    if row is None:
        return False
    repo.lock_organization()
    _lock_balance(repo, str(row[0]))
    return True


def _insufficient(available: Decimal, currency: str) -> ProblemError:
    return ProblemError(
        ErrorCode.INSUFFICIENT_BUDGET,
        detail=(
            "The organization budget pool does not cover this amount. Add money to the pool "
            "or reduce the amount."
        ),
        checks={
            "problem": "organization_pool_insufficient",
            "available": str(available),
            "currency": currency,
        },
    )


def move(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    entry: LedgerEntry,
    evidence_ref: str | None,
) -> None:
    """Draw a ledger entry's amount (positive) or return it (negative), once per ledger entry.

    The caller holds one of the two locks above and posted the entry in the same transaction, so a
    refusal here rolls the entry back. `allow_negative_budget` never applies; `post_entry` has
    already refused to return more than the project was given.
    """
    repo = LedgerRepository(conn, scope)
    available = _lock_balance(repo, entry.currency)
    if entry.amount > available:
        raise _insufficient(available, entry.currency)
    repo.execute(
        "UPDATE org_pool_balance SET drawn=drawn+%(amount)s "
        "WHERE org_id=%(org_id)s AND currency=%(currency)s",
        {"amount": entry.amount, "currency": entry.currency},
    )
    repo.execute(
        "INSERT INTO org_pool_entry(org_id,kind,amount,currency,reason,effective_date,"
        "evidence_ref,actor_id,ledger_entry_id) VALUES(%(org_id)s,%(kind)s,%(amount)s,"
        "%(currency)s,%(reason)s,%(date)s,%(evidence)s,%(actor)s,%(entry)s)",
        {
            "kind": "draw" if entry.amount > 0 else "return",
            "amount": abs(entry.amount),
            "currency": entry.currency,
            "reason": entry.reason,
            "date": entry.effective_date,
            "evidence": evidence_ref,
            "actor": entry.actor_id,
            "entry": entry.id,
        },
    )


def _entry(row: tuple[object, ...]) -> PoolEntryRead:
    values = dict(zip(_ENTRY_FIELDS, row, strict=True))
    values["amount"] = format(cast(Decimal, values["amount"]), ".4f")
    return PoolEntryRead.model_validate(values)


def fund(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    body: PoolFundingCreate,
    actor_id: UUID,
    idempotency_key: str,
) -> PoolEntryRead:
    """Add money to the pool, or withdraw it (negative), never below zero."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = LedgerRepository(conn, scope)
        repo.lock_organization()
        amount = quantize(body.amount, body.currency)
        if amount == 0:
            raise invalid("The amount rounds to zero. Correct the amount.", field="amount")
        columns = ", ".join(_ENTRY_FIELDS)
        prior = repo.execute(
            f"SELECT {columns} FROM org_pool_entry "
            "WHERE org_id=%(org_id)s AND idempotency_key=%(key)s",
            {"key": idempotency_key},
        ).fetchone()
        if prior is not None:
            recorded = _entry(prior)
            if (
                Decimal(recorded.amount),
                recorded.currency,
                recorded.reason,
                recorded.effective_date,
                recorded.evidence_ref,
            ) != (amount, body.currency, body.reason, body.effective_date, body.evidence_ref):
                raise ProblemError(
                    ErrorCode.IDEMPOTENCY_KEY_REUSED,
                    detail="This key already identifies another entry. Use a new key.",
                    checks={"problem": "idempotency_conflict"},
                )
            return recorded
        if _org_setting(repo, ENFORCED) is not True:
            raise conflict(
                "pool_not_enforced",
                "The organization budget pool is off. Turn it on in settings, then add money.",
            )
        if body.evidence_ref is None and _org_setting(repo, "budget.evidence_required") is True:
            raise invalid(
                "Supporting evidence is required. Supply an evidence reference.",
                field="evidence_ref",
            )
        available = _lock_balance(repo, body.currency)
        if available + amount < 0:
            raise _insufficient(available, body.currency)
        repo.execute(
            "UPDATE org_pool_balance SET funded=funded+%(amount)s "
            "WHERE org_id=%(org_id)s AND currency=%(currency)s",
            {"amount": amount, "currency": body.currency},
        )
        row = repo.execute(
            "INSERT INTO org_pool_entry(org_id,kind,amount,currency,reason,effective_date,"
            "evidence_ref,actor_id,idempotency_key) VALUES(%(org_id)s,'funding',%(amount)s,"
            "%(currency)s,%(reason)s,%(date)s,%(evidence)s,%(actor)s,%(key)s) "
            f"RETURNING {columns}",
            {
                "amount": amount,
                "currency": body.currency,
                "reason": body.reason,
                "date": body.effective_date,
                "evidence": body.evidence_ref,
                "actor": actor_id,
                "key": idempotency_key,
            },
        ).fetchone()
        assert row is not None
        created = _entry(row)
        after: dict[str, object] = {
            "entry_id": created.id,
            "amount": amount,
            "currency": body.currency,
            "effective_date": body.effective_date.isoformat(),
        }
        AuditWriter(cast(AuditConnection, conn), scope).write(
            actor=AuditActor(ActorKind.USER, actor_id),
            action="budget.pool.fund",
            target_type="organization",
            target_id=scope.org_id,
            outcome=Outcome.SUCCESS,
            after_source=after,
            after_fields=tuple(after),
        )
        return created


def read(conn: psycopg.Connection[tuple[object, ...]], scope: Scope) -> PoolRead:
    """Balances per currency and the newest 100 entries."""
    with tenant_transaction(cast(RlsSession, conn), scope):
        repo = LedgerRepository(conn, scope)
        balances = repo.execute(
            "SELECT currency,funded,drawn,available FROM org_pool_balance "
            "WHERE org_id=%(org_id)s ORDER BY currency"
        ).fetchall()
        entries = repo.execute(
            f"SELECT {', '.join(_ENTRY_FIELDS)} FROM org_pool_entry "
            "WHERE org_id=%(org_id)s ORDER BY id DESC LIMIT 100"
        ).fetchall()
        return PoolRead(
            balances=[
                PoolBalanceRead(
                    currency=str(r[0]),
                    funded=format(cast(Decimal, r[1]), ".4f"),
                    drawn=format(cast(Decimal, r[2]), ".4f"),
                    available=format(cast(Decimal, r[3]), ".4f"),
                )
                for r in balances
            ],
            entries=[_entry(r) for r in entries],
        )


def _enforced_guard(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    unit_id: UUID | None,
    value: JsonValue | None,
) -> None:
    """The settings writer holds the organization lock, so no draw is in flight."""
    repo = LedgerRepository(conn, scope)
    if value is True or repo.execute("SELECT to_regclass('org_pool_entry')").fetchone() == (None,):
        return
    if repo.execute("SELECT 1 FROM org_pool_entry WHERE org_id=%(org_id)s LIMIT 1").fetchone():
        raise conflict(
            "pool_in_use",
            "The organization budget pool already has entries. Keep it turned on.",
        )


setting_guards.register(ENFORCED, _enforced_guard)
