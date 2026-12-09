"""The KPI registry: definitions live in code, reviewed, never edited through an endpoint."""

import hashlib
import json
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal, get_args

from flo.modules.budget.service import Period
from flo.modules.reporting.schemas import ScopeKind

CURRENCY_BASIS = (
    "Organization base currency. Project balances held in another currency are converted at "
    "the latest ECB rate published on or before today; the rate date is returned with the "
    "value. Stored amounts are never converted. A single project is reported in its own "
    "currency."
)
_PROJECT_PERIODS: tuple[Period, ...] = ("mtd", "qtd", "ytd", "fiscal_year", "life", "range")
TIME_BASIS: Mapping[ScopeKind, tuple[Period, ...]] = {
    "project": _PROJECT_PERIODS,
    "organization": ("life",),
    "unit": ("life",),
}
Audience = Literal["executive", "operational"]


@dataclass(frozen=True)
class KpiDefinition:
    code: str
    version: int
    name: str
    definition: str
    source: str
    calculation: str
    time_basis: Mapping[ScopeKind, tuple[Period, ...]]
    currency_basis: str
    refresh: Literal["live"]
    audiences: frozenset[Audience]
    unit: Literal["money", "percent"]


def _kpi(
    code: str,
    name: str,
    definition: str,
    calculation: str,
    unit: Literal["money", "percent"] = "money",
) -> KpiDefinition:
    return KpiDefinition(
        code=code,
        version=1,
        name=name,
        definition=definition,
        source="project_balance via budget.service",
        calculation=calculation,
        time_basis=TIME_BASIS,
        currency_basis=CURRENCY_BASIS,
        refresh="live",
        audiences=frozenset(get_args(Audience)),
        unit=unit,
    )


_DEFINITIONS = (
    _kpi(
        "budget.allocated",
        "Allocated",
        "Budget allocated to projects in scope.",
        "SUM(allocated); non-base currencies converted, see currency_basis",
    ),
    _kpi(
        "budget.reserved",
        "Reserved",
        "Budget held by submitted requisitions that are not yet committed.",
        "SUM(reserved); non-base currencies converted, see currency_basis",
    ),
    _kpi(
        "budget.committed",
        "Committed",
        "Budget committed to purchase orders and not yet invoiced.",
        "SUM(committed); non-base currencies converted, see currency_basis",
    ),
    _kpi(
        "budget.actual",
        "Actual",
        "Spend recorded against projects in scope.",
        "SUM(actual); non-base currencies converted, see currency_basis",
    ),
    _kpi(
        "budget.available",
        "Available",
        "Allocated budget not yet reserved, committed or spent.",
        "allocated - (reserved + committed + actual), derived after conversion",
    ),
    _kpi(
        "budget.utilization",
        "Utilization",
        "Share of the allocated budget that is reserved, committed or spent.",
        "(reserved + committed + actual) / allocated; null when allocated is 0",
        "percent",
    ),
)
REGISTRY: Mapping[str, KpiDefinition] = {d.code: d for d in _DEFINITIONS}


def fingerprint(kpi: KpiDefinition) -> str:
    """SHA-256 of every governed field except the version and the code."""
    basis = json.dumps({k: list(v) for k, v in sorted(kpi.time_basis.items())})
    text = "|".join(
        (
            kpi.name,
            kpi.definition,
            kpi.source,
            kpi.calculation,
            kpi.currency_basis,
            basis,
            ",".join(sorted(kpi.audiences)),
            kpi.unit,
        )
    )
    return hashlib.sha256(text.encode()).hexdigest()


def lock() -> dict[str, dict[str, object]]:
    return {
        c: {"version": k.version, "sha256": fingerprint(k)} for c, k in sorted(REGISTRY.items())
    }


if __name__ == "__main__":
    if sys.argv[1:] != ["--lock"]:
        raise SystemExit("usage: python -m flo.modules.reporting.kpis --lock")
    print(json.dumps(lock(), indent=2))
