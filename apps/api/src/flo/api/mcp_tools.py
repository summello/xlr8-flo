"""The eight read-only tools of the MCP endpoint (E30-S15 P2, P5, P6).

Each tool runs the endpoint function its screen's GET route runs, behind that route's own
permission dependency, and copies named fields into its own output model. A route's model is
never passed through.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Annotated, Any, get_args, get_type_hints
from uuid import UUID

from fastapi import Request, Response
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StringConstraints,
    ValidationInfo,
    field_validator,
)

from flo.api import approvals, budget, projects, purchasing, requisitions, search
from flo.kernel.email import APP_ORIGIN
from flo.kernel.errors import ErrorCode, ProblemError
from flo.modules.projects.schemas import ProjectStatus
from flo.modules.purchasing.schemas import PoTab
from flo.modules.requisitions.schemas import RequisitionStatus

_CUT = 500
_PAGE = 25
_SEARCH_PAGE = 10  # the search route's own maximum
_NO_BUDGET = "You do not have access to this project's budget."


# -- arguments ----------------------------------------------------------------------------------

# PostgreSQL refuses a NUL, which would otherwise read as our own failure.
_NO_NUL = r"^[^\x00]*$"
Query = Annotated[str, StringConstraints(max_length=100, pattern=_NO_NUL)]
SearchQuery = Annotated[str, StringConstraints(min_length=2, max_length=100, pattern=_NO_NUL)]
Cursor = Annotated[str, StringConstraints(max_length=2000, pattern=_NO_NUL)] | None


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SearchArguments(Arguments):
    query: SearchQuery


class ListProjectsArguments(Arguments):
    query: Query = ""
    status: ProjectStatus | None = None
    cursor: Cursor = None


class IdArguments(Arguments):
    id: UUID


class ListRequisitionsArguments(Arguments):
    query: Query = ""
    status: RequisitionStatus | None = None
    project_id: UUID | None = None
    mine: StrictBool = False
    cursor: Cursor = None


class ListPurchaseOrdersArguments(Arguments):
    query: Query | None = None
    tab: PoTab = "all"
    cursor: Cursor = None


class CursorArguments(Arguments):
    cursor: Cursor = None


# -- answers ------------------------------------------------------------------------------------


def _cut(value: object) -> object:
    if isinstance(value, str) and len(value) > _CUT:
        return value[: _CUT - 1] + "…"
    return value


class Value(BaseModel):
    """Stored text is cut at 500 characters wherever it appears (P5)."""

    model_config = ConfigDict(extra="forbid")

    @field_validator("*")
    @classmethod
    def cut_stored_text(cls, value: object, info: ValidationInfo) -> object:
        if info.field_name in ("next_cursor", "url"):  # ours, and useless when cut
            return value
        if isinstance(value, list):
            return [_cut(item) for item in value]
        return _cut(value)


class Answer(Value):
    as_of: datetime = Field(default_factory=lambda: datetime.now(UTC))


class Hit(Value):
    id: UUID
    number: str
    label: str
    status: str
    url: str


class HitGroup(Value):
    type: str
    hits: list[Hit]
    more: bool


class SearchAnswer(Answer):
    groups: list[HitGroup]


class ProjectItem(Value):
    id: UUID
    number: str
    name: str
    status: str
    business_unit: str | None
    owner_name: str | None
    health: str
    currency: str
    allocated: str | None
    available: str | None
    url: str


class ProjectsAnswer(Answer):
    total: int
    projects: list[ProjectItem]
    next_cursor: str | None


class Balance(Value):
    allocated: str
    reserved: str
    committed: str
    actual: str
    available: str
    currency: str


class ProjectAnswer(Answer):
    id: UUID
    number: str
    name: str
    description: str | None
    status: str
    business_unit: str | None
    owner_name: str | None
    sponsor_names: list[str | None]
    department_code: str
    ledger_account_code: str
    planned_start: str | None
    planned_end: str | None
    percent_complete: int
    health: str
    currency: str
    balance: Balance | None
    balance_note: str | None
    url: str


class RequisitionItem(Value):
    id: UUID
    number: str
    title: str
    status: str
    project_number: str | None
    project_name: str | None
    business_unit: str
    requester_name: str | None
    needed_by: str | None
    estimate: str
    currency: str
    url: str


class RequisitionsAnswer(Answer):
    total: int
    requisitions: list[RequisitionItem]
    next_cursor: str | None


class RequisitionLine(Value):
    line_no: int
    line_type: str
    description: str
    quantity: str
    uom_code: str
    unit_price: str
    amount: str
    currency: str


class RequisitionAnswer(Answer):
    id: UUID
    number: str
    title: str
    status: str
    project_id: UUID | None
    project_number: str | None
    project_name: str | None
    business_unit: str
    requester_name: str | None
    justification: str | None
    needed_by: str | None
    department_code: str | None
    ledger_account_code: str | None
    submitted_at: str | None
    decided_at: str | None
    estimate: str
    currency: str
    lines: list[RequisitionLine]
    url: str


class OrderItem(Value):
    id: UUID
    number: str
    vendor_name: str
    status: str
    revision: int
    created_at: str
    total: str
    currency: str
    url: str


class OrdersAnswer(Answer):
    orders: list[OrderItem]
    next_cursor: str | None


class OrderLine(Value):
    line_no: int
    description: str
    uom_code: str
    quantity: str
    unit_price: str
    line_total: str


class OrderAnswer(Answer):
    id: UUID
    number: str
    vendor_name: str | None
    status: str
    revision: int
    created_at: str
    needed_by: str | None
    requisition_id: UUID
    currency: str
    price_total: str
    tax_total: str
    freight_total: str
    total: str
    lines: list[OrderLine]
    url: str


class ApprovalItem(Value):
    document_type: str
    document_id: UUID
    number: str
    title: str
    requester_name: str | None
    requester_note: str | None
    step: int
    steps: int
    due_at: str | None
    status: str
    amount: str | None
    currency: str | None
    url: str


class ApprovalsAnswer(Answer):
    total: int
    approvals: list[ApprovalItem]
    next_cursor: str | None


# -- the tools ----------------------------------------------------------------------------------

type Connection = Any  # the request's autocommit connection, inside a read-only transaction


def _guard(endpoint: Callable[..., object], parameter: str) -> Callable[..., Any]:
    """The dependency the GET route itself declares: the same check, never a copy of it (P3)."""
    hint = get_type_hints(endpoint, include_extras=True)[parameter]
    return get_args(hint)[1].dependency  # type: ignore[no-any-return]


def _url(path: str) -> str:
    return f"{APP_ORIGIN}{path}"


def _text(value: object) -> str | None:
    if value is None:
        return None
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


_PATHS = {
    "project": "/projects",
    "requisition": "/requisitions",
    "rfq": "/sourcing/rfqs",
    "purchase_order": "/purchase-orders",
    "vendor": "/vendors",
}


def _search(args: SearchArguments, request: Request, connection: Connection) -> SearchAnswer:
    scopes = {
        name: _guard(search.search, name)(request)
        for name in ("projects", "requisitions", "rfqs", "orders", "vendors")
    }
    found = search.search(connection=connection, q=args.query, limit=_SEARCH_PAGE, **scopes)
    return SearchAnswer(
        groups=[
            HitGroup(
                type=group.type,
                more=group.more,
                hits=[
                    Hit(
                        id=hit.id,
                        number=hit.number,
                        label=hit.label,
                        status=hit.status,
                        url=_url(f"{_PATHS[group.type]}/{hit.id}"),
                    )
                    for hit in group.hits
                ],
            )
            for group in found.groups
        ]
    )


def _list_projects(
    args: ListProjectsArguments, request: Request, connection: Connection
) -> ProjectsAnswer:
    page = projects.list_projects(
        request,
        _guard(projects.list_projects, "granted")(request),
        connection,
        q=args.query,
        status=args.status,
        cursor=args.cursor,
        page_size=_PAGE,
    )
    return ProjectsAnswer(
        total=page.total,
        next_cursor=page.next_cursor,
        projects=[
            ProjectItem(
                id=row.id,
                number=row.number,
                name=row.name,
                status=row.status,
                business_unit=row.bu_name,
                owner_name=row.owner_name,
                health=row.health,
                currency=row.currency,
                allocated=row.allocated,
                available=row.available,
                url=_url(f"/projects/{row.id}"),
            )
            for row in page.rows
        ],
    )


def _get_project(args: IdArguments, request: Request, connection: Connection) -> ProjectAnswer:
    context = _guard(projects.get_project, "context")(
        request, projects.project_bin_target(args.id, connection)
    )
    row = projects.get_project(args.id, context, connection, request)
    balance, note = None, None
    try:
        ledger = _guard(budget.read_balance, "context")(
            request, budget.project_target(args.id, connection)
        )
    except ProblemError as refusal:
        if refusal.code not in (ErrorCode.FORBIDDEN, ErrorCode.NOT_FOUND):
            raise
        note = _NO_BUDGET
    else:
        read = budget.read_balance(args.id, ledger, connection, budget.BalanceParameters())
        balance = Balance(
            allocated=read.allocated,
            reserved=read.reserved,
            committed=read.committed,
            actual=read.actual,
            available=read.available,
            currency=read.currency,
        )
    return ProjectAnswer(
        id=row.id,
        number=row.number,
        name=row.name,
        description=row.description,
        status=row.status,
        business_unit=row.bu_name,
        owner_name=row.owner_name,
        sponsor_names=[person.name for person in row.sponsors],
        department_code=row.department_code,
        ledger_account_code=row.ledger_account_code,
        planned_start=_text(row.planned_start),
        planned_end=_text(row.planned_end),
        percent_complete=row.percent_complete,
        health=row.health,
        currency=row.currency,
        balance=balance,
        balance_note=note,
        url=_url(f"/projects/{row.id}"),
    )


def _list_requisitions(
    args: ListRequisitionsArguments, request: Request, connection: Connection
) -> RequisitionsAnswer:
    page = requisitions.list_requisitions(
        _guard(requisitions.list_requisitions, "granted")(request),
        connection,
        q=args.query,
        status=args.status,
        project_id=args.project_id,
        requester="me" if args.mine else None,
        cursor=args.cursor,
        page_size=_PAGE,
    )
    return RequisitionsAnswer(
        total=page.total,
        next_cursor=page.next_cursor,
        requisitions=[
            RequisitionItem(
                id=row.id,
                number=row.number,
                title=row.title,
                status=row.status,
                project_number=row.project_number,
                project_name=row.project_name,
                business_unit=row.bu_name,
                requester_name=row.requester_name,
                needed_by=_text(row.needed_by),
                estimate=row.estimate,
                currency=row.currency,
                url=_url(f"/requisitions/{row.id}"),
            )
            for row in page.rows
        ],
    )


def _get_requisition(
    args: IdArguments, request: Request, connection: Connection
) -> RequisitionAnswer:
    context = _guard(requisitions.get_requisition, "context")(
        request, requisitions.requisition_bin_target(args.id, connection)
    )
    row = requisitions.get_requisition(args.id, context, connection, Response(), request)
    reader = _guard(requisitions.get_lines, "context")(
        request, requisitions.requisition_target(args.id, connection)
    )
    lines = requisitions.get_lines(args.id, reader, connection)
    return RequisitionAnswer(
        id=row.id,
        number=row.number,
        title=row.title,
        status=row.status,
        project_id=row.project_id,
        project_number=row.project_number,
        project_name=row.project_name,
        business_unit=row.bu_name,
        requester_name=row.requester_name,
        justification=row.justification,
        needed_by=_text(row.needed_by),
        department_code=row.department_code,
        ledger_account_code=row.ledger_account_code,
        submitted_at=_text(row.submitted_at),
        decided_at=_text(row.decided_at),
        estimate=row.estimate,
        currency=row.currency,
        lines=[
            RequisitionLine(
                line_no=line.line_no,
                line_type=line.line_type,
                description=line.description,
                quantity=line.quantity,
                uom_code=line.uom_code,
                unit_price=line.unit_price,
                amount=line.amount,
                currency=line.currency,
            )
            for line in lines.rows
        ],
        url=_url(f"/requisitions/{row.id}"),
    )


def _list_purchase_orders(
    args: ListPurchaseOrdersArguments, request: Request, connection: Connection
) -> OrdersAnswer:
    page = purchasing.list_purchase_orders(
        _guard(purchasing.list_purchase_orders, "granted")(request),
        connection,
        tab=args.tab,
        cursor=args.cursor,
        q=args.query,
    )
    return OrdersAnswer(
        next_cursor=page.next_cursor,
        orders=[
            OrderItem(
                id=row.id,
                number=row.number,
                vendor_name=row.vendor_name,
                status=row.status,
                revision=row.revision,
                created_at=row.created_at.isoformat(),
                total=row.total,
                currency=row.currency,
                url=_url(f"/purchase-orders/{row.id}"),
            )
            for row in page.rows
        ],
    )


def _get_purchase_order(args: IdArguments, request: Request, connection: Connection) -> OrderAnswer:
    context = _guard(purchasing.get_purchase_order, "context")(
        request, purchasing.po_target(args.id, connection)
    )
    row = purchasing.get_purchase_order(args.id, context, connection, request, Response())
    vendor = row.vendor_snapshot.get("trading_name") or row.vendor_snapshot.get("legal_name")
    return OrderAnswer(
        id=row.id,
        number=row.number,
        vendor_name=vendor,
        status=row.status,
        revision=row.revision,
        created_at=row.created_at.isoformat(),
        needed_by=_text(row.needed_by),
        requisition_id=row.requisition_id,
        currency=row.currency,
        price_total=row.price_total,
        tax_total=row.tax_total,
        freight_total=row.freight_total,
        total=row.total,
        lines=[
            OrderLine(
                line_no=line.line_no,
                description=line.description,
                uom_code=line.uom_code,
                quantity=line.quantity,
                unit_price=line.unit_price,
                line_total=line.line_total,
            )
            for line in row.lines
        ],
        url=_url(f"/purchase-orders/{row.id}"),
    )


def _my_pending_approvals(
    args: CursorArguments, request: Request, connection: Connection
) -> ApprovalsAnswer:
    page = approvals.inbox_route(
        _guard(approvals.inbox_route, "user")(request),
        connection,
        view="pending",
        cursor=args.cursor,
    )
    return ApprovalsAnswer(
        total=page.total,
        next_cursor=page.next_cursor,
        approvals=[
            ApprovalItem(
                document_type=row.document_type,
                document_id=row.document_id,
                number=row.number,
                title=row.title,
                requester_name=row.requester_name,
                requester_note=row.requester_note,
                step=row.step.index,
                steps=row.step.of,
                due_at=_text(row.due_at),
                status=row.status_word,
                amount=row.amount.amount if row.amount else None,
                currency=row.amount.currency if row.amount else None,
                url=_url(row.href),
            )
            for row in page.rows
        ],
    )


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    title: str
    description: str
    arguments: type[Arguments]
    answer: type[Answer]
    run: Callable[[Any, Request, Connection], Answer]
    target_type: str | None = None  # the record a `get_*` call is audited against

    def describe(self) -> dict[str, object]:
        return {
            "name": self.name,
            "title": self.title,
            "description": self.description,
            "inputSchema": self.arguments.model_json_schema(),
            "outputSchema": self.answer.model_json_schema(mode="serialization"),
            "annotations": {"readOnlyHint": True, "openWorldHint": False},
        }


TOOLS = {
    tool.name: tool
    for tool in (
        Tool(
            "search",
            "Search",
            "Find projects, requisitions, RFQs, purchase orders and vendors by name or number.",
            SearchArguments,
            SearchAnswer,
            _search,
        ),
        Tool(
            "list_projects",
            "List projects",
            "List projects, 25 a page. Gives allocated and available only, and only to a person "
            "who may read the whole organization's ledger; get_project has the rest.",
            ListProjectsArguments,
            ProjectsAnswer,
            _list_projects,
        ),
        Tool(
            "get_project",
            "Get a project",
            "One project with its budget balance: allocated, reserved, committed, actual and "
            "available.",
            IdArguments,
            ProjectAnswer,
            _get_project,
            "project",
        ),
        Tool(
            "list_requisitions",
            "List requisitions",
            "List requisitions with their estimates, 25 a page. Set mine to see your own.",
            ListRequisitionsArguments,
            RequisitionsAnswer,
            _list_requisitions,
        ),
        Tool(
            "get_requisition",
            "Get a requisition",
            "One requisition with its lines.",
            IdArguments,
            RequisitionAnswer,
            _get_requisition,
            "requisition",
        ),
        Tool(
            "list_purchase_orders",
            "List purchase orders",
            "List purchase orders with their totals.",
            ListPurchaseOrdersArguments,
            OrdersAnswer,
            _list_purchase_orders,
        ),
        Tool(
            "get_purchase_order",
            "Get a purchase order",
            "One purchase order with its totals and lines.",
            IdArguments,
            OrderAnswer,
            _get_purchase_order,
            "purchase_order",
        ),
        Tool(
            "my_pending_approvals",
            "My pending approvals",
            "The approvals waiting on you.",
            CursorArguments,
            ApprovalsAnswer,
            _my_pending_approvals,
        ),
    )
}
