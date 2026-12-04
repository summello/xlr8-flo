"""RPT-012 gates (E15-S03): every report field is classified and every read is filtered."""

import inspect
from pathlib import Path

from pydantic import BaseModel

from flo.modules.budget import service as budget
from flo.modules.reporting import schemas, service, summaries


def every(model: str, kind: str, fields: str) -> dict[str, str]:
    return {f"{model}.{field}": kind for field in fields.split()}


# rows: passed the row filter. definition: configuration. request: the caller's own input.
# reference: published rates. status: organization freshness metadata. A new field is classified
# here; one needing a guard other than the row filter names that guard in the same change.
CLASSES = {
    **every("KpiValueRead", "rows", "value fx"),
    **every("KpiValueRead", "definition", "code version currency"),
    **every("KpiValueRead", "request", "scope period range as_of"),
    **every("KpiValueRead", "status", "refresh refreshed_at"),
    **every(
        "KpiDefinitionRead",
        "definition",
        "code version name definition source calculation time_basis currency_basis "
        "refresh audiences unit",
    ),
    **every("KpiFx", "reference", "from_currency rate effective_date source"),
    **every("KpiScope", "request", "kind id"),
    **every("KpiRange", "request", "start end"),
    **every("LedgerDayCurrency", "rows", "currency allocated reserved committed actual"),
    **every("LedgerDayTotals", "rows", "totals"),
    **every("LedgerDayTotals", "status", "status"),
    **every(
        "SummaryStatus",
        "status",
        "summary status as_of refreshed_at last_attempt_at last_attempt",
    ),
    **every("BudgetSummary", "rows", "totals abandoned"),
    **every("SummaryCurrency", "rows", "currency allocated reserved committed actual available"),
    **every("AbandonedCurrency", "rows", "currency allocated reserved committed actual"),
}


def test_every_report_field_is_classified():
    models = [
        cls
        for _, cls in inspect.getmembers(schemas, inspect.isclass)
        if issubclass(cls, BaseModel) and cls.__module__ == schemas.__name__
    ]
    models += [budget.BudgetSummary, budget.SummaryCurrency, budget.AbandonedCurrency]
    actual = {f"{cls.__name__}.{field}" for cls in models for field in cls.model_fields}
    assert actual == set(CLASSES)


def test_reporting_reads_no_field_guarded_source():
    sources = {str(path): path.read_text() for path in Path(service.__file__).parent.rglob("*.py")}
    sources["budget_summary"] = inspect.getsource(budget.budget_summary)
    offenders = [
        (name, guarded)
        for name, text in sources.items()
        for guarded in ("vendor_sensitive", "custom_field_value", "custom_field_search")
        if guarded in text
    ]
    assert offenders == []


def test_no_unfiltered_reporting_read():
    for read in (budget.budget_summary, summaries.ledger_day_totals, service.values):
        granted = inspect.signature(read).parameters["granted"]
        assert granted.kind is inspect.Parameter.KEYWORD_ONLY, read.__name__
        assert granted.default is inspect.Parameter.empty, read.__name__
