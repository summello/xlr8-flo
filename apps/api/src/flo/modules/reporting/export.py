"""One report, one snapshot, one audit row (E15-S08): the dashboard's own reads, then a render."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import date, datetime
from functools import cache
from typing import Literal, cast
from uuid import UUID
from zoneinfo import ZoneInfo, available_timezones

import psycopg
from psycopg.pq import TransactionStatus

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.kernel.xlsx import XLSX_TYPE
from flo.modules.customfields import service as customfields
from flo.modules.org.service import OrgService
from flo.modules.reporting import drill, render
from flo.modules.reporting.kpis import REGISTRY, KpiDefinition
from flo.modules.reporting.schemas import (
    DrillOrganization,
    DrillProjectNode,
    DrillUnitNode,
    KpiScope,
    KpiValueRead,
    TimeSeriesRead,
)
from flo.modules.reporting.timeseries import time_series

MAX_EXPORT_ROWS = 5_000  # drill.py's own ceiling; E15-S09 moves larger exports to the job queue

Format = Literal["html", "pdf", "xlsx"]
Grain = Literal["year", "quarter", "fiscal_period", "month", "week"]
ChartPeriod = Literal["mtd", "qtd", "ytd", "fiscal_year", "range"]
Node = DrillOrganization | DrillUnitNode | DrillProjectNode

MEDIA: dict[Format, str] = {"html": "text/html", "pdf": "application/pdf", "xlsx": XLSX_TYPE}
_ORDER = tuple(f"budget.{b}" for b in ("allocated", "reserved", "committed", "actual", "available"))


@dataclass(frozen=True)
class ExportView:
    grain: Grain
    period: ChartPeriod
    start: date | None
    end: date | None


@dataclass(frozen=True)
class Marks:
    decimal: str
    group: str


@dataclass(frozen=True)
class ExportFile:
    data: bytes
    media_type: str
    filename: str
    window: tuple[str, str]  # the resolved date range, as the audit row records it


@dataclass(frozen=True)
class ExportData:
    """Everything a file may contain: served read models, unchanged, and their context."""

    title: str
    subject: str
    organization: str
    generated_at: datetime
    zone: str
    view: ExportView
    marks: Marks
    definitions: Sequence[KpiDefinition]
    values: Sequence[KpiValueRead]
    series: TimeSeriesRead
    whole: TimeSeriesRead  # grain=range: the whole-period bucket, never summed here (D-52)
    node: Node
    filters: Sequence[str] = ()  # tag filters already applied to every read
    dimensions: Sequence[customfields.ReportDimensionRead] = ()
    # project id -> dimension id -> the project's own tag names
    row_tags: Mapping[UUID, Mapping[UUID, list[str]]] = field(default_factory=dict)


@cache
def _zones() -> frozenset[str]:
    return frozenset(available_timezones())


def table_row_count(node: Node) -> int:
    """Rendered table rows: one per (node, currency), one for a node with none."""
    nodes = [row.totals for row in node.rows]
    if isinstance(node, DrillUnitNode):
        nodes += [child.totals for child in node.units]
    if isinstance(node, DrillProjectNode):
        nodes.append(node.own)
    return sum(max(1, len(totals)) for totals in nodes)


def _invalid(field: str, message: str) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=field, message=message),),
    )


def check_request(time_zone: str, marks: Marks) -> None:
    if time_zone not in _zones():
        raise _invalid("time_zone", "Use an IANA time zone name, for example Europe/Berlin.")
    if marks.decimal == marks.group:
        raise _invalid("group_mark", "The group mark must differ from the decimal mark.")


def export_report(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    actor_id: UUID,
    target: KpiScope,
    view: ExportView,
    fmt: Format,
    time_zone: str,
    marks: Marks,
    *,
    granted: GrantedScopes,
    filters: Sequence[str] = (),
) -> ExportFile:
    file, _ = build_export(
        conn,
        scope,
        actor_id,
        target,
        view,
        fmt,
        time_zone,
        marks,
        granted=granted,
        max_rows=MAX_EXPORT_ROWS,
        audit=True,
        filters=filters,
    )
    return file


def audit_export(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    actor_id: UUID,
    target: KpiScope,
    fmt: Format,
    view: ExportView,
    window: tuple[str, str],
    rows: int,
    extra: dict[str, object] | None = None,
) -> None:
    audit_event(
        cast(AuditConnection, conn),
        scope,
        actor=AuditActor(ActorKind.USER, actor_id),
        action="report.export",
        target_type="report",
        target_id=target.id,
        after={
            "format": fmt,
            "scope": target.kind,
            "grain": view.grain,
            "period": view.period,
            "from": window[0],
            "to": window[1],
            "rows": rows,
            **(extra or {}),
        },
    )


def build_export(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    actor_id: UUID,
    target: KpiScope,
    view: ExportView,
    fmt: Format,
    time_zone: str,
    marks: Marks,
    *,
    granted: GrantedScopes,
    max_rows: int,
    audit: bool,
    filters: Sequence[str] = (),
) -> tuple[ExportFile, int]:
    """One REPEATABLE READ snapshot, read and rendered; returns the file and its row count."""
    check_request(time_zone, marks)
    # The guards' reads are finished; SET TRANSACTION must open the export's own transaction.
    if conn.info.transaction_status != TransactionStatus.IDLE:
        conn.commit()
    with conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
        with tenant_transaction(cast(RlsSession, conn), scope):
            data = _read(conn, scope, target, view, time_zone, marks, granted, max_rows)
            data = replace(data, filters=filters)
            rows = table_row_count(data.node)
            if data.node.next_cursor is not None or rows > max_rows:
                detail = (
                    f"This report has more than {max_rows:,} rows, too many to export at once. "
                    "Export a business unit or a project report instead."
                )
                raise ProblemError(
                    ErrorCode.VALIDATION_FAILED,
                    detail=detail,
                    checks={"problem": "export_too_large"},
                )
            renderer = {
                "html": render.render_html,
                "pdf": render.render_pdf,
                "xlsx": render.render_xlsx,
            }[fmt]
            content = renderer(data)
            window = (str(data.series.range.start), str(data.series.range.end))
            if audit:
                audit_export(conn, scope, actor_id, target, fmt, view, window, rows)
    day = data.generated_at.astimezone(ZoneInfo(time_zone)).date()
    name = f"xlr8flo-{target.kind}-report-{day}.{fmt}"
    return ExportFile(content, MEDIA[fmt], name, window), rows


def _read(
    conn: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    target: KpiScope,
    view: ExportView,
    time_zone: str,
    marks: Marks,
    granted: GrantedScopes,
    max_rows: int,
) -> ExportData:
    from flo.modules.reporting import service  # service re-exports this module

    clock = conn.execute("SELECT now()").fetchone()
    assert clock is not None
    definitions = sorted(
        (k for k in REGISTRY.values() if "executive" in k.audiences),
        key=lambda k: (_ORDER.index(k.code) if k.code in _ORDER else len(_ORDER), k.code),
    )
    codes = [k.code for k in definitions]
    values = service.values(conn, scope, codes, target, "life", None, None, None, granted=granted)
    window = (view.period, None, view.start, view.end)
    series = time_series(conn, scope, target, view.grain, *window, granted=granted)
    whole = time_series(conn, scope, target, "range", *window, granted=granted)
    node: Node
    if target.id is None:
        node = drill.organization(conn, scope, None, max_rows, granted=granted)
        title, subject = "Executive Report", "Whole organisation"
    elif target.kind == "unit":
        node = drill.unit(conn, scope, target.id, None, max_rows, granted=granted)
        name = f"{node.unit.code} {node.unit.name}"
        noun = "Business unit" if node.unit.kind == "bu" else "Operating unit"
        title, subject = f"Business Unit Report — {name}", f"{noun} {name}"
    else:
        node = drill.project(conn, scope, target.id, None, max_rows, granted=granted)
        name = f"{node.project.number} {node.project.name}"
        title, subject = f"Project Report — {name}", f"Project {name}"
    dimensions: list[customfields.ReportDimensionRead] = []
    row_tags: dict[UUID, dict[UUID, list[str]]] = {}
    if not isinstance(node, DrillOrganization):  # unit rows hold no tags
        dimensions = customfields.reportable_groups(conn, scope, granted)
        ids = [row.id for row in node.rows]
        if isinstance(node, DrillProjectNode):
            ids.append(node.project.id)
        # ponytail: one tag read per project row (at most MAX_EXPORT_ROWS); batch it in
        # customfields if a large unit export gets slow.
        for project_id in ids if dimensions else []:
            held = row_tags.setdefault(project_id, {})
            # a reportable group is never restricted, so no permission is ever asked
            for tag in customfields.export_tags(
                conn, scope, "project", project_id, lambda _: False
            ):
                held.setdefault(tag.group_id, []).append(tag.tag_name)
    return ExportData(
        dimensions=dimensions,
        row_tags=row_tags,
        title=title,
        subject=subject,
        organization=OrgService(conn, scope).display_name(),
        generated_at=cast(datetime, clock[0]),
        zone=time_zone,
        view=view,
        marks=marks,
        definitions=definitions,
        values=values,
        series=series,
        whole=whole,
        node=node,
    )
