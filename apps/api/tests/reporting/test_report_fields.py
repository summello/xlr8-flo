"""RPT-012 gates (E15-S03): every report field is classified and every read is filtered."""

import inspect
from pathlib import Path

from pydantic import BaseModel

from flo.modules.budget import service as budget
from flo.modules.reporting import (
    breakdown,
    drill,
    export,
    schemas,
    service,
    summaries,
    timeseries,
)


def every(model: str, kind: str, fields: str) -> dict[str, str]:
    return {f"{model}.{field}": kind for field in fields.split()}


# rows: passed the row filter. definition: configuration. request: the caller's own input.
# reference: published rates. status: organization freshness metadata. A new field is classified
# here; one needing a guard other than the row filter names that guard in the same change.
# record: a document's identity, guarded by that document's own view permission
# (requisition.view, purchase_order.view), as its own read route is (E15-S04 D4).
# dimension: a label group and its tags, guarded by customfields.reportable_groups over the
# caller's report.view grant (E16-S10 P4).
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
    **every("DrillUnit", "rows", "id parent_id code name kind active totals"),
    **every("DrillProject", "rows", "id number name status totals"),
    **every("DrillOrganization", "rows", "totals rows next_cursor"),
    **every("DrillUnitNode", "rows", "unit units rows next_cursor"),
    **every("DrillProjectNode", "rows", "project own rows next_cursor"),
    **every("DrillDocument", "rows", "source_type currency allocated reserved committed actual"),
    **every("DrillDocument", "record", "document_id number"),
    **every("DrillDocumentPage", "rows", "rows next_cursor"),
    **every("DrillDocumentPage", "request", "project_id"),
    **every("DrillOrganization", "status", "refresh refreshed_at"),
    **every("DrillUnitNode", "status", "refresh refreshed_at"),
    **every("DrillProjectNode", "status", "refresh refreshed_at"),
    **every("DrillDocumentPage", "status", "refresh refreshed_at"),
    **every("TimeSeriesRead", "rows", "buckets"),
    **every("TimeSeriesRead", "reference", "fx"),
    **every("TimeSeriesRead", "definition", "currency"),
    **every("TimeSeriesRead", "request", "scope grain period range as_of"),
    **every("TimeSeriesRead", "status", "summary"),
    **every("TimeBucket", "rows", "allocated reserved committed actual available"),
    # derived from the request and the fiscal calendar; no row value
    **every("TimeBucket", "request", "starts_on ends_on fiscal_year number"),
    **every("BreakdownRow", "rows", "tag_id name retired swatch trees totals"),
    **every("BreakdownRead", "rows", "rows"),
    **every("BreakdownRead", "dimension", "group"),
    **every("BreakdownRead", "definition", "overlapping"),
    **every("BreakdownRead", "request", "scope"),
    **every("BreakdownRead", "status", "refresh refreshed_at"),
    # E15-S16: a shared view is a pointer with no figure. The list and the locked read are filtered
    # by report.view at the view's target (shared_views._VISIBLE, D-58).
    **every(
        "SharedViewRead",
        "rows",
        "id name unit_id project_id grain period from_date to_date status version "
        "tag_ids no_value_ids",
    ),
    **every("SharedViewList", "rows", "views"),
    # the caller's own report.publish at the organization; every write re-checks it
    **every("SharedViewList", "grant", "can_publish"),
    **every(
        "SharedViewWrite",
        "request",
        "name unit_id project_id grain period from_date to_date tag_ids no_value_ids",
    ),
    # a person's own export row: requester only, and the file re-checks report.view (D-60)
    **every("ReportExportRead", "record", "id file_name size_bytes rows"),
    **every("ReportExportRead", "request", "format target request"),
    **every(
        "ReportExportRead", "status", "status progress error created_at finished_at expires_at"
    ),
    **every("ReportExportView", "request", "grain period start end"),
    **every("ReportExportProgress", "status", "current total message"),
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
    reads = [
        (read, "granted")
        for read in (
            budget.budget_summary,
            summaries.ledger_day_totals,
            summaries.ledger_day_series,
            timeseries.time_series,
            service.values,
            drill.organization,
            drill.unit,
            drill.project,
            drill.documents,
            export.export_report,
            breakdown.breakdown,
            export.build_export,
        )
    ] + [(drill.documents, "requisitions"), (drill.documents, "purchase_orders")]
    for read, name in reads:
        granted = inspect.signature(read).parameters[name]
        assert granted.kind is inspect.Parameter.KEYWORD_ONLY, (read.__name__, name)
        assert granted.default is inspect.Parameter.empty, (read.__name__, name)
