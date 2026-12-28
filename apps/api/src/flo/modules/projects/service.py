"""Transactional root-project creation and optimistic detail updates."""

import base64
import builtins
import json
from collections.abc import Callable, Sequence
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Annotated, Final, cast
from uuid import UUID, uuid4

import psycopg
from pydantic import Field, TypeAdapter, ValidationError

from flo.kernel.audit import ActorKind, AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import GrantedScopes, granted_params, granted_rows
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError, conflict
from flo.kernel.money import currency_exponent, quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.service import lock_instance, record_contributor, require_workflow
from flo.modules.customfields.service import (
    DocumentKey,
    FieldFilter,
    FieldPermits,
    FormField,
    filter_documents,
    form_fields,
    grid_values,
    require_tags,
    write_values,
)
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    emails_by_id,
    names_by_id,
    register_project_scope,
    user_exists,
)
from flo.modules.org.service import (
    MasterCodeUnusable,
    NumberingService,
    OrgService,
    assert_usable,
    assert_within,
    codes_read,
    list_currencies,
)
from flo.modules.projects.hierarchy import Hierarchy
from flo.modules.projects.lifecycle import Lifecycle, blocked_by_holdings, invalid
from flo.modules.projects.lifecycle import (
    register_open_document_counter as register_open_document_counter,
)
from flo.modules.projects.lifecycle import (
    unregister_open_document_counter as unregister_open_document_counter,
)
from flo.modules.projects.models import COLUMNS, FIELDS, ProjectRepository
from flo.modules.projects.risk_indicators import risk_indicators as compute_risk_indicators
from flo.modules.projects.risks import Risks
from flo.modules.projects.schedule import Schedule, with_variance
from flo.modules.projects.schemas import (
    BudgetRequest,
    ChildrenPage,
    Direction,
    MilestoneCreate,
    MilestonePatch,
    MilestoneRead,
    PathRead,
    PhaseCreate,
    PhasePatch,
    PhaseRead,
    ProjectCreate,
    ProjectGridRow,
    ProjectGridValues,
    ProjectGroup,
    ProjectLookupOption,
    ProjectPage,
    ProjectPatch,
    ProjectRead,
    ProjectRef,
    ProjectSort,
    ProjectStatus,
    RiskIndicatorsRead,
    TransitionAvailable,
    TransitionCreate,
    TreeNode,
    TreeRead,
)

# D-54 (operator, 7 Dec 2026): a project's custom fields are final at these statuses only.
CUSTOM_FIELDS_FINAL: Final = ("completed", "abandoned")

CUSTOM_FILTERS: Final[TypeAdapter[list[FieldFilter]]] = TypeAdapter(
    Annotated[list[FieldFilter], Field(max_length=5)]
)

# Which projects the caller may list (`p` is project); params from _granted_params.
LISTABLE: Final = """p.status <> 'deleted'
    AND (%(org_wide)s OR p.bu_id = ANY(%(bu_ids)s::uuid[])
         OR p.id = ANY(%(project_ids)s::uuid[]))"""


def _granted_params(granted: GrantedScopes | None) -> dict[str, object]:
    return {
        "org_wide": granted is None or granted.org_wide,
        "bu_ids": list(granted.bu_ids) if granted else [],
        "project_ids": list(granted.project_ids) if granted else [],
    }


def _no_field_grants(code: str) -> bool:
    """No field-level grant: a field with its own read or edit permission refuses; the others
    follow the project's own permission, already checked."""
    return False


def main_project_short() -> ProblemError:
    """The refusal for a child the main project cannot cover; it carries no balance figures
    (they need ledger.read, which neither the creator nor the approver necessarily holds)."""
    return ProblemError(
        ErrorCode.INSUFFICIENT_BUDGET,
        detail="The main project cannot cover this budget. Lower the budget or ask "
        "for funds to be added to the main project.",
        checks={"problem": "insufficient_budget"},
    )


class ProjectService:
    def __init__(
        self,
        connection: psycopg.Connection[tuple[object, ...]],
        scope: Scope,
        actor_id: UUID | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.connection = connection
        self.scope = scope
        self.actor_id = actor_id
        self.settings = settings
        self.repo = ProjectRepository(connection, scope)
        self.risks = Risks(self.repo, actor_id)

    def _get(
        self, project_id: UUID, *, lock: bool = False, include_deleted: bool = False
    ) -> dict[str, object]:
        row = self.repo.get(project_id, lock=lock, include_deleted=include_deleted)
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return row

    def _read(self, row: dict[str, object]) -> ProjectRead:
        # The BU name is project metadata required by the detail breadcrumb.
        unit = self.repo.execute(
            "SELECT name FROM org_unit WHERE org_id = %(org_id)s AND id = %(id)s",
            {"id": row["bu_id"]},
        ).fetchone()
        sponsor_ids = self._sponsors_of([row])[cast(UUID, row["id"])]
        owner_id = cast(UUID, row["owner_id"])
        ids = [owner_id, *sponsor_ids]
        conn = cast(IdentityAuthorizationConnection, self.connection)
        emails, names = emails_by_id(conn, ids), names_by_id(conn, ids)
        return self._with_codes(
            ProjectRead.model_validate(
                with_variance(
                    row
                    | {
                        "bu_name": str(unit[0]) if unit is not None else None,
                        "sponsor_ids": sponsor_ids,
                        "owner_name": names.get(owner_id),
                        "owner_email": emails.get(owner_id),
                        "sponsors": [
                            {"id": s, "name": names.get(s), "email": emails[s]}
                            for s in sponsor_ids
                            if s in emails
                        ],
                    }
                )
            )
        )

    def _sponsors_of(self, rows: list[dict[str, object]]) -> dict[UUID, list[UUID]]:
        """Every sponsor per project in one query; a project that predates sponsor lists
        falls back to its `sponsor_id`."""
        found: dict[UUID, list[UUID]] = {}
        ids = [cast(UUID, r["id"]) for r in rows]
        for project_id, user_id in self.repo.execute(
            "SELECT project_id, user_id FROM project_sponsor WHERE org_id = %(org_id)s "
            "AND project_id = ANY(%(ids)s) ORDER BY user_id",
            {"ids": ids},
        ).fetchall():
            found.setdefault(cast(UUID, project_id), []).append(cast(UUID, user_id))
        return {
            cast(UUID, r["id"]): found.get(cast(UUID, r["id"]))
            or ([cast(UUID, r["sponsor_id"])] if r["sponsor_id"] else [])
            for r in rows
        }

    def sponsors(self, project_id: UUID, *, include_deleted: bool = False) -> list[UUID]:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self._get(project_id, include_deleted=include_deleted)
            return self._sponsors_of([row])[project_id]

    def _with_codes(self, project: ProjectRead) -> ProjectRead:
        # ponytail: four master lookups per row; batch if a page of 50 shows up in a profile.
        project.codes = codes_read(
            self.connection, self.scope, project.department_code, project.ledger_account_code
        )
        project.codes_expired = project.codes.expired
        return project

    def lock(self, project_id: UUID) -> ProjectRead:
        """Take the project row lock and read it (callers plan against the locked state)."""
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            return self._read(self._get(project_id, lock=True))

    def substitute_codes(
        self,
        project_id: UUID,
        changes: dict[str, str],
        reason: str,
        action: str = "project.code_substitute",
    ) -> ProjectRead:
        """Replace master codes on a project (D-M2-25); the ledger keeps what it posted."""
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            before = self._get(project_id, lock=True)
            if not changes:
                return self._read(before)
            after = before | changes
            self.repo.execute(
                "UPDATE project SET department_code=%(department_code)s,"
                "ledger_account_code=%(ledger_account_code)s "
                "WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": project_id}
                | {k: after[k] for k in ("department_code", "ledger_account_code")},
            )
            keys = ("department_code", "ledger_account_code")
            self._audit(
                action,
                project_id,
                {k: before[k] for k in keys},
                {k: after[k] for k in keys} | {"reason": reason},
            )
            return self._read(self._get(project_id))

    def get(self, project_id: UUID, *, include_deleted: bool = False) -> ProjectRead:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            return self._read(self._get(project_id, include_deleted=include_deleted))

    def transition(
        self,
        project_id: UUID,
        body: TransitionCreate,
        version: str | None,
        permitted: Callable[[str], bool],
    ) -> ProjectRead:
        if version is None:
            raise ProblemError(
                ErrorCode.BAD_REQUEST, detail="Supply If-Match with the project version."
            )
        try:
            expected = int(version)
        except ValueError as exc:
            raise ProblemError(
                ErrorCode.BAD_REQUEST, detail="If-Match must contain an integer version."
            ) from exc
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            lock_instance(self.connection, self.scope, "project", project_id)
            lifecycle = Lifecycle(self.repo, self.actor_id)
            before, blocked = lifecycle.snapshot(project_id, for_update=True)
            # A competing submit loses by state after waiting for the document lock.
            if body.to == "approval_pending" and before["status"] != "draft":
                raise conflict(
                    "invalid_transition",
                    "This status transition is invalid. Choose an available action.",
                )
            if before["version"] != expected:
                raise conflict(
                    "stale_version", "The project changed. Reload it and retry the transition."
                )
            problems = lifecycle.evaluate(before, blocked, body, permitted)
            if problems:
                raise problems[0]
            if body.to == "approval_pending":
                require_workflow(
                    self.connection,
                    self.scope,
                    "project",
                    cast(UUID | None, before["bu_id"]),
                    "Projects",
                )
                self._submission_ready(project_id, before)
                require_tags(
                    self.connection,
                    self.scope,
                    "project",
                    project_id,
                    cast(UUID, before["bu_id"]),
                    permitted,
                )
            lifecycle.write(before, blocked, body)
            after = self._get(project_id)
            self._audit(
                "project.transition",
                project_id,
                before,
                after | {"override": body.override, "blocked_by": blocked, "reason": body.reason},
            )
            return self._read(after)

    def _submission_ready(self, project_id: UUID, row: dict[str, object]) -> None:
        """A project is submitted with the budget it asks for and at least one sponsor."""
        errors = []
        if row["requested_budget"] is None:
            errors.append(("budget", "Enter the budget this project asks for."))
        if not self.sponsors(project_id):
            errors.append(("sponsor_ids", "Name at least one sponsor."))
        if not errors and row["parent_id"] is not None:
            self.check_main_currency(cast(UUID, row["parent_id"]), cast(str, row["currency"]))
            self.check_main_funds(
                cast(UUID, row["parent_id"]), cast(Decimal, row["requested_budget"])
            )
        if errors:
            raise ProblemError(
                ErrorCode.VALIDATION_FAILED,
                detail=f"Fix {len(errors)} things before you submit. Nothing was submitted.",
                checks={"problem": "submission_invalid"},
                errors=tuple(ProblemFieldError(field=f, message=m) for f, m in errors),
            )

    def approval_outcome(
        self, project_id: UUID, status: ProjectStatus, reason: str | None
    ) -> ProjectRead:
        """Called after the engine locks its instance, or for automatic activation."""
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            lifecycle = Lifecycle(self.repo, self.actor_id)
            before, blocked = lifecycle.snapshot(project_id, for_update=True)
            if before["status"] != "approval_pending":
                raise conflict("invalid_transition", "The project is no longer awaiting approval.")
            lifecycle.write(before, blocked, TransitionCreate(to=status, reason=reason))
            after = self._get(project_id)
            if status == "active":
                self._fund_on_approval(after)
            self._audit(
                "project.activated" if status == "active" else "project.transition",
                project_id,
                before,
                after | {"reason": reason},
            )
            return self._read(after)

    def _fund_on_approval(self, row: dict[str, object]) -> None:
        """Allocate the requested budget: direct for a main project, a transfer for a child.

        Runs inside the approval decision's transaction. Funding rows are locked, in id order,
        before the posting validates availability; a child short of funds fails the whole
        approval and nothing is written.
        """
        if row["requested_budget"] is None or self.actor_id is None:
            return
        from flo.modules.budget.schemas import AllocationCreate
        from flo.modules.budget.service import (
            InsufficientBudget,
            allocate,
            lock_balance,
            post_entry,
            post_legs,
        )
        from flo.modules.org.service import today

        project_id = cast(UUID, row["id"])
        parent_id = cast(UUID | None, row["parent_id"])
        body = AllocationCreate.model_validate(
            {
                "amount": format(cast(Decimal, row["requested_budget"]), "f"),
                "currency": row["currency"],
                "effective_date": today(),
                "reason": f"Project {row['number']} approved",
                "evidence_ref": f"project:{row['number']}",
            }
        )
        key = f"project:{project_id}:fund"
        if parent_id is None:
            allocate(self.connection, self.scope, project_id, body, self.actor_id, key)
            return
        # Ascending id order fixes the lock order against every other funding command;
        # post_entry also takes the FOR UPDATE lock before it validates availability, which is
        # what gives lock-before-validate.
        for node_id in sorted((parent_id, project_id)):
            lock_balance(self.connection, self.scope, node_id)
        parent = self.get(parent_id)
        if parent.currency != row["currency"]:
            raise conflict(
                "currency_mismatch",
                f"The main project is in {parent.currency}, this project in {row['currency']}. "
                "Use matching currencies.",
            )
        try:
            post_legs(
                self.connection,
                self.scope,
                body,
                self.actor_id,
                key,
                [(parent, -body.amount, ":out"), (self.get(project_id), body.amount, ":in")],
                allow_negative=False,
                poster=post_entry,
            )
        except InsufficientBudget as exc:
            raise main_project_short() from exc

    def lookup_projects(
        self, q: str, limit: int, can_read: Callable[[UUID], bool]
    ) -> list[ProjectLookupOption]:
        """Active projects that can be a main project, filtered to those the caller may read."""
        if not 1 <= limit <= 50:
            raise invalid("limit", "Choose a limit from 1 to 50.")
        # ponytail: filters the first 50 matches per call; add a resolver-side filter when an
        # organization holds thousands of projects the caller cannot read.
        page = self.list(q=q.strip(), status="active", page_size=50)
        rows = []
        for project in page.rows:
            if not can_read(project.id):
                continue
            full = self.depth_of(project.id) >= 5
            rows.append(
                ProjectLookupOption(
                    value=str(project.id),
                    label=f"{project.number} {project.name}",
                    disabled=full,
                    note="at the five-level limit" if full else None,
                )
            )
            if len(rows) == limit:
                break
        return rows

    def lookup_people(self, q: str, limit: int) -> list[ProjectLookupOption]:
        """Active members of the organization, matched by email or name, for naming sponsors."""
        if not 1 <= limit <= 50:
            raise invalid("limit", "Choose a limit from 1 to 50.")
        escaped = q.strip().casefold().replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            found = self.repo.execute(
                "SELECT i.id,i.email,i.display_name FROM identity i "
                "WHERE i.status='active' AND EXISTS ("
                "SELECT 1 FROM user_role r WHERE r.org_id=%(org_id)s AND r.user_id=i.id) "
                "AND (lower(i.email) LIKE %(like)s OR lower(i.display_name) LIKE %(like)s) "
                "ORDER BY lower(i.email) LIMIT %(limit)s",
                {"like": "%" + escaped + "%", "limit": limit},
            ).fetchall()
        return [
            ProjectLookupOption(
                value=str(r[0]), label=str(r[2] or r[1]), note=str(r[1]) if r[2] else None
            )
            for r in found
        ]

    def check_main_funds(self, parent_id: UUID, amount: Decimal) -> None:
        """Advisory, unlocked: refuse a child whose main project cannot cover it now.

        Approval repeats the check under the lock. This path needs only project.create and
        project.read, so the refusal carries no balance: the figures need ledger.read.
        """
        from flo.modules.budget.service import get_balance

        if get_balance(self.connection, self.scope, parent_id).available < amount:
            raise main_project_short()

    def check_main_currency(self, parent_id: UUID, currency: str) -> None:
        """A child draws from its main project, so both must hold the same currency."""
        parent = self.get(parent_id)  # 404 for an unknown or foreign project
        if parent.currency != currency:
            raise invalid(
                "parent_id",
                f"The main project is in {parent.currency}, this project in {currency}. "
                "Choose a main project in the same currency.",
                "currency_mismatch",
            )

    def _check_budget(
        self, budget: BudgetRequest | None, currency: str, parent_id: UUID | None
    ) -> None:
        """Currency, precision and (for a child) main-project funds of a requested budget."""
        if budget is None:
            return
        if budget.currency != currency:
            raise invalid(
                "budget",
                f"The budget is in {budget.currency}, the project in {currency}. "
                "Use the project currency.",
                "currency_mismatch",
            )
        if quantize(budget.amount, currency) != budget.amount:
            raise invalid(
                "budget",
                f"{currency} allows {currency_exponent(currency)} decimal places. "
                "Round the budget to that precision.",
                "amount_precision",
            )
        if parent_id is not None:
            self.check_main_currency(parent_id, currency)
            self.check_main_funds(parent_id, budget.amount)

    def available_transitions(
        self, project_id: UUID, permitted: Callable[[str], bool]
    ) -> list[TransitionAvailable]:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            lifecycle = Lifecycle(self.repo, self.actor_id)
            project, blocked = lifecycle.snapshot(project_id, for_update=False)
            return lifecycle.available(project, blocked, permitted)

    def phases(self, project_id: UUID) -> list[PhaseRead]:
        return Schedule(self.repo, self.actor_id).phases(project_id)

    def milestones(self, project_id: UUID) -> list[MilestoneRead]:
        return Schedule(self.repo, self.actor_id).milestones(project_id)

    def write_phase(
        self, project_id: UUID, body: PhaseCreate | PhasePatch, phase_id: UUID | None = None
    ) -> PhaseRead:
        return cast(PhaseRead, Schedule(self.repo, self.actor_id).write(project_id, body, phase_id))

    def write_milestone(
        self, project_id: UUID, body: MilestoneCreate | MilestonePatch, mid: UUID | None = None
    ) -> MilestoneRead:
        return cast(MilestoneRead, Schedule(self.repo, self.actor_id).write(project_id, body, mid))

    def delete(self, project_id: UUID) -> None:
        """Soft-delete a draft project; its number and external reference stay on the row.

        # ponytail: dependents (sub-projects, requisitions) are left as they are, hidden from the
        # tree; cascade them in the Bin story if a draft parent with live children must be refused.
        """
        from flo.modules.budget.service import get_balance, lock_balance

        conn = self.connection
        with tenant_transaction(cast(RlsSession, conn), self.scope):
            # Balance before project: the posting lock order (D-44). No row means never funded.
            try:
                lock_balance(conn, self.scope, project_id)
            except ProblemError as error:
                if error.code != ErrorCode.NOT_FOUND:
                    raise
            before = self._get(project_id, lock=True)
            if before["status"] != "draft":
                raise conflict("not_draft", "Only a draft can be deleted.")
            # Re-read under the project lock: a first posting may have created the row while
            # this waited for it. Unlocked, so the lock order is never reversed.
            try:
                balance = get_balance(conn, self.scope, project_id)
            except ProblemError as error:
                if error.code != ErrorCode.NOT_FOUND:
                    raise
            else:
                if any((balance.allocated, balance.reserved, balance.committed, balance.actual)):
                    raise conflict(
                        "balance_not_zero",
                        "This project still holds budget. Release or transfer it before deleting.",
                    )
            self.repo.execute(
                "UPDATE project SET status='deleted',version=version+1,"
                "deleted_at=now(),deleted_by=%(actor)s "
                "WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": project_id, "actor": self.actor_id},
            )
            self._audit("project.delete", project_id, before, {"status": "deleted"})

    def list_deleted(
        self, granted: GrantedScopes, after: tuple[str, str, UUID, int] | None, limit: int
    ) -> list[dict[str, object]]:
        """Deleted drafts the caller could delete (project.update), newest first (E30-S03)."""
        params: dict[str, object] = {**granted_params(granted), "limit": limit}
        boundary = ""
        if after is not None:
            boundary = (
                " AND (COALESCE(deleted_at,'-infinity'),'project',id,0) "
                "< (%(at)s::timestamptz,%(type)s::text,%(after_id)s::uuid,%(wv)s::int)"
            )
            params.update(zip(("at", "type", "after_id", "wv"), after, strict=True))
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            rows = self.repo.execute(
                "SELECT id,number,name,deleted_by,deleted_at,version FROM project "
                f"WHERE org_id=%(org_id)s AND status='deleted' AND {granted_rows('id')}"
                + boundary
                + " ORDER BY deleted_at DESC NULLS LAST,id DESC LIMIT %(limit)s",
                params,
            ).fetchall()
        keys = ("id", "number", "title", "deleted_by", "deleted_at", "lock_version")
        return [
            dict(zip(keys, row, strict=True), type="project", workflow_version=None) for row in rows
        ]

    def restore(self, project_id: UUID, expected_version: int) -> None:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            before = self._get(project_id, lock=True, include_deleted=True)
            if before["version"] != expected_version:
                raise conflict("stale_version", "This record has changed. Reload and retry.")
            if before["status"] != "deleted":
                raise ProblemError(ErrorCode.NOT_FOUND)
            row = self.repo.execute(
                "SELECT parent.status,p.generated_by_requisition_id,p.source_requisition_id "
                "FROM project p LEFT JOIN project parent "
                "ON parent.org_id=p.org_id AND parent.id=p.parent_id "
                "WHERE p.org_id=%(org_id)s AND p.id=%(id)s",
                {"id": project_id},
            ).fetchone()
            assert row is not None
            if row[0] == "deleted":
                raise conflict(
                    "parent_unavailable",
                    "Its parent project is deleted. Restore the parent first.",
                )
            # Generated sub-projects are never counted against the plan (org/plans.py).
            if row[1] is None and row[2] is None:
                assert_within(self.connection, self.scope.org_id, "projects")
            self.repo.execute(
                "UPDATE project SET status='draft',version=version+1,"
                "deleted_at=NULL,deleted_by=NULL WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": project_id},
            )
            self._audit("project.restore", project_id, before, {"status": "draft"})

    def get_status(self, project_id: UUID) -> str:
        return self.get(project_id).status

    def _audit(
        self,
        action: str,
        project_id: UUID,
        before: dict[str, object] | None,
        after: dict[str, object],
    ) -> None:
        audit_event(
            cast(AuditConnection, self.connection),
            self.scope,
            actor=AuditActor(ActorKind.USER, self.actor_id),
            action=action,
            target_type="project",
            target_id=project_id,
            outcome=Outcome.SUCCESS,
            before=before,
            after=after,
        )

    def _user(self, field: str, user_id: UUID | None) -> None:
        if user_id is not None and not user_exists(
            cast(IdentityAuthorizationConnection, self.connection), self.scope, user_id
        ):
            raise invalid(field, f"{user_id} is not a user of this organization. Choose a member.")

    def _dates(self, start: date | None, end: date | None) -> None:
        if start is not None and end is not None and end < start:
            raise invalid(
                "planned_end", "Planned end precedes start. Choose an end on or after start."
            )

    def _resolve_currency(self, body: ProjectCreate) -> tuple[ProjectCreate, str]:
        """D-22: a new project holds the organization's base currency, and only that."""
        base = OrgService(self.connection, self.scope).base_currency()
        if base is None:
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail="The organization has no base currency. Ask an organization "
                "administrator to set it before creating a project.",
                checks={"problem": "base_currency_unset"},
            )
        if body.currency is not None and body.currency != base:
            raise invalid(
                "currency",
                f"Projects hold budgets in the organization's base currency, {base}. "
                "Purchase orders may use other currencies.",
                "currency_not_base",
            )
        return body.model_copy(update={"currency": base}), base

    def create(self, body: ProjectCreate, field_permits: FieldPermits | None = None) -> ProjectRead:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            body, currency = self._resolve_currency(body)
            OrgService(self.connection, self.scope).get_unit(body.bu_id)
            if body.parent_id is not None:
                parent = self.depth_of(body.parent_id)
                if parent >= 5:
                    raise invalid(
                        "parent_id",
                        "The parent is at level five. Choose a shallower parent.",
                        "project_depth_exceeded",
                    )
            on_date = datetime.now(UTC).date()
            codes: dict[str, str] = {}
            for field, kind in [
                ("department_code", "department"),
                ("ledger_account_code", "ledger_account"),
            ]:
                code = cast(str, getattr(body, field))
                try:
                    codes[field] = assert_usable(
                        self.connection, self.scope, kind, code, on_date
                    ).code
                except MasterCodeUnusable as exc:
                    raise invalid(
                        field, f"Code {exc.code} is {exc.reason}. Choose a usable code.", exc.reason
                    ) from exc
            if currency not in {item.code for item in list_currencies()}:
                raise invalid(
                    "currency", "Unknown ISO 4217 currency. Choose a valid currency code."
                )
            owner = body.owner_id or self.actor_id
            if owner is None:
                raise RuntimeError("project creation requires an actor")
            self._user("owner_id", owner)
            self._user("sponsor_id", body.sponsor_id)
            for sponsor in body.sponsor_ids:
                self._user("sponsor_ids", sponsor)
            if body.parent_id is not None:
                self.check_main_currency(body.parent_id, currency)
            self._check_budget(body.budget, currency, body.parent_id)
            self._dates(body.planned_start, body.planned_end)
            assert_within(self.connection, self.scope.org_id, "projects")
            created = self._insert_project(body, codes=codes, owner=owner, on_date=on_date)
            if body.sponsor_ids:
                apply_sponsors(self.connection, self.scope, created.id, body.sponsor_ids)
                created = self.get(created.id)
                created.sponsor_ids = self.sponsors(created.id)
            write_values(
                self.connection,
                self.scope,
                AuditActor(ActorKind.USER, self.actor_id),
                "project",
                DocumentKey(created.id),
                permits=field_permits or _no_field_grants,
                unit_id=body.bu_id,
                on=on_date,
                document_currency=currency,
                values=body.custom_fields,
                creating=True,
                frozen=False,
            )
            return created

    def _insert_project(
        self,
        body: ProjectCreate,
        *,
        codes: dict[str, str],
        owner: UUID,
        on_date: date,
        status: str = "draft",
        generated_by_requisition_id: UUID | None = None,
        audit_reason: str | None = None,
        source_requisition_id: UUID | None = None,
    ) -> ProjectRead:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            number = NumberingService(self.settings or Settings(), self.scope).allocate(
                body.bu_id, "project", on_date
            )
            project_id = uuid4()
            values = (
                body.model_dump()
                | codes
                | {
                    "status": status,
                    "generated_by_requisition_id": generated_by_requisition_id,
                    "source_requisition_id": source_requisition_id,
                    "id": project_id,
                    "number": number,
                    "owner_id": owner,
                    "created_by": self.actor_id,
                    "requested_budget": body.budget.amount if body.budget else None,
                }
            )
            try:
                with self.connection.transaction():
                    inserted = self.repo.execute(
                        """INSERT INTO project(id, org_id, bu_id, parent_id, number, name,
                        description, external_ref,
                        owner_id, sponsor_id, department_code, ledger_account_code, currency,
                        planned_start, planned_end, created_by, status,
                        generated_by_requisition_id, source_requisition_id, requested_budget)
                        VALUES (%(id)s, %(org_id)s, %(bu_id)s, %(parent_id)s, %(number)s, %(name)s,
                        %(description)s, %(external_ref)s, %(owner_id)s, %(sponsor_id)s,
                        %(department_code)s,
                        %(ledger_account_code)s, %(currency)s, %(planned_start)s, %(planned_end)s,
                        %(created_by)s, %(status)s, %(generated_by_requisition_id)s,
                        %(source_requisition_id)s, %(requested_budget)s)
                        ON CONFLICT (org_id, bu_id, number)
                        DO NOTHING RETURNING id""",
                        values,
                    ).fetchone()
            except psycopg.errors.UniqueViolation as exc:
                if exc.diag.constraint_name != "project_external_ref":
                    raise
                raise external_ref_locked() from exc
            except psycopg.errors.CheckViolation as exc:
                if exc.diag.message_primary != "project depth exceeded":
                    raise
                raise invalid(
                    "parent_id",
                    "The parent is at level five. Choose a shallower parent.",
                    "project_depth_exceeded",
                ) from exc
            if inserted is None:
                raise ProblemError(
                    ErrorCode.CONFLICT,
                    detail=(
                        "The numbering format produced an existing number. "
                        "Choose a distinct format."
                    ),
                    checks={"problem": "duplicate_number"},
                )
            self.repo.execute(
                "INSERT INTO project_balance(project_id, org_id, bu_id, currency) "
                "VALUES (%(project_id)s, %(org_id)s, %(bu_id)s, %(currency)s)",
                {"project_id": project_id, "bu_id": body.bu_id, "currency": body.currency},
            )
            register_project_scope(
                cast(IdentityAuthorizationConnection, self.connection),
                self.scope,
                project_id,
                parent_kind="project" if body.parent_id is not None else "bu",
                parent_id=body.parent_id or body.bu_id,
            )
            row = self._get(project_id)
            if source_requisition_id is None:
                self._audit("project.create", project_id, None, row)
            else:
                after = row | {
                    "requisition_id": source_requisition_id,
                    "source": "requisition",
                }
                audit_event(
                    cast(AuditConnection, self.connection),
                    self.scope,
                    actor=AuditActor(ActorKind.USER, self.actor_id),
                    action="project.create",
                    target_type="project",
                    target_id=project_id,
                    outcome=Outcome.SUCCESS,
                    reason=audit_reason,
                    after=after,
                )
            return self._read(row)

    def create_generated(
        self,
        body: ProjectCreate,
        *,
        generated_by_requisition_id: UUID | None,
        source_requisition_id: UUID | None,
        reason: str,
    ) -> ProjectRead:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            if body.parent_id is None:
                body, _ = self._resolve_currency(body)
            else:
                # A generated sub-project draws from its main project, so it keeps that currency:
                # a main project that predates D-22 must still take approvals.
                self.check_main_currency(body.parent_id, cast(str, body.currency))
            return self._insert_project(
                body,
                codes={
                    "department_code": body.department_code,
                    "ledger_account_code": body.ledger_account_code,
                },
                owner=cast(UUID, body.owner_id),
                on_date=datetime.now(UTC).date(),
                status="active",
                generated_by_requisition_id=generated_by_requisition_id,
                audit_reason=reason,
                source_requisition_id=source_requisition_id or generated_by_requisition_id,
            )

    def ancestors(self, project_id: UUID) -> list[ProjectRef]:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            return Hierarchy(self.repo).ancestors(project_id)

    def descendants(self, project_id: UUID, include_self: bool = True) -> list[ProjectRef]:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            return Hierarchy(self.repo).descendants(project_id, include_self)

    def lowest_common_ancestor(self, a: UUID, b: UUID) -> ProjectRef | None:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            return Hierarchy(self.repo).common_path(a, b)[0]

    def path_between(self, a: UUID, b: UUID) -> PathRead:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            return Hierarchy(self.repo).common_path(a, b)[1]

    def depth_of(self, project_id: UUID) -> int:
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self.repo.execute(
                "SELECT depth FROM project WHERE org_id = %(org_id)s AND id = %(id)s",
                {"id": project_id},
            ).fetchone()
            if row is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            return cast(int, row[0])

    def children(
        self,
        project_id: UUID,
        cursor: str | None = None,
        page_size: int = 50,
        *,
        granted: GrantedScopes,
    ) -> ChildrenPage:
        if not 1 <= page_size <= 50:
            raise invalid("page_size", "Choose a page size between 1 and 50.")
        number, cursor_id = "", UUID(int=0)
        if cursor is not None:
            try:
                decoded = json.loads(base64.urlsafe_b64decode(cursor).decode())
                number, cursor_id = decoded["number"], UUID(decoded["id"])
                if not isinstance(number, str) or decoded["parent"] != str(project_id):
                    raise ValueError("cursor mismatch")
            except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                raise invalid("cursor", "Invalid cursor. Restart paging.") from exc
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            self._get(project_id)
            rows = self.repo.execute(
                f"""SELECT id, parent_id, root_id, number, name, status, depth FROM project
                WHERE org_id = %(org_id)s AND parent_id = %(parent)s AND status <> 'deleted'
                AND {granted_rows("id")}
                AND (number, id) > (%(number)s, %(cursor_id)s)
                ORDER BY number, id LIMIT %(limit)s""",
                {
                    "parent": project_id,
                    "number": number,
                    "cursor_id": cursor_id,
                    "limit": page_size + 1,
                    **granted_params(granted),
                },
            ).fetchall()
            from flo.modules.projects.hierarchy import FIELDS as REF_FIELDS

            records = [
                ProjectRef.model_validate(dict(zip(REF_FIELDS, row, strict=True)))
                for row in rows[:page_size]
            ]
            next_cursor = None
            if len(rows) > page_size:
                last = records[-1]
                next_cursor = base64.urlsafe_b64encode(
                    json.dumps(
                        {"parent": str(project_id), "number": last.number, "id": str(last.id)}
                    ).encode()
                ).decode()
            return ChildrenPage(rows=records, next_cursor=next_cursor)

    def tree(
        self,
        project_id: UUID,
        max_depth: int = 5,
        balances: bool = False,
        *,
        granted: GrantedScopes,
        ledger_granted: GrantedScopes | None,
    ) -> TreeRead:
        if balances and ledger_granted is None:
            raise ValueError("balances need ledger_granted")
        ledger: dict[str, object] = {"ledger_all": False, "ledger_projects": []}
        if ledger_granted is not None:
            ledger = {
                key.replace("granted", "ledger"): value
                for key, value in granted_params(ledger_granted).items()
            }
        in_ledger = granted_rows("w.id").replace("%(granted_", "%(ledger_")
        if not 1 <= max_depth <= 5:
            raise invalid("max_depth", "Choose a depth between 1 and 5.")
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            rows = self.repo.execute(
                f"""WITH RECURSIVE walk AS (
                SELECT id, parent_id, number, name, status, depth, 1 AS depth_guard
                FROM project WHERE org_id = %(org_id)s AND id = %(id)s AND status <> 'deleted'
                UNION
                SELECT p.id, p.parent_id, p.number, p.name, p.status, p.depth, depth_guard + 1
                FROM walk JOIN project p ON p.parent_id = walk.id AND p.org_id = %(org_id)s
                AND p.status <> 'deleted' AND {granted_rows("p.id")}
                WHERE depth_guard < 6 AND depth_guard < %(max_depth)s
                ) , bounded AS (SELECT DISTINCT ON (depth, id) * FROM walk
                ORDER BY depth, id LIMIT 501)
                SELECT w.id,w.parent_id,w.number,w.name,w.status,w.depth,
                COALESCE(b.allocated,0)::text,
                (COALESCE(b.reserved,0)+COALESCE(b.committed,0)+COALESCE(b.actual,0))::text,
                COALESCE(b.available,0)::text, p.currency,
                CASE WHEN b.allocated <> 0 THEN
                round((b.allocated-b.available)*100/b.allocated,1)::text END,
                COALESCE(b.reserved,0)::text, COALESCE(b.committed,0)::text,
                COALESCE(b.actual,0)::text, {in_ledger}
                FROM bounded w JOIN project p ON p.id=w.id AND p.org_id=%(org_id)s
                LEFT JOIN project_balance b ON b.project_id=w.id AND b.org_id=%(org_id)s
                AND %(balances)s ORDER BY w.depth,w.id""",
                {
                    "id": project_id,
                    "max_depth": max_depth,
                    "balances": balances,
                    **granted_params(granted),
                    **ledger,
                },
            ).fetchall()
            if not rows:
                raise ProblemError(ErrorCode.NOT_FOUND)
            nodes: dict[UUID, TreeNode] = {}
            for row in rows[:500]:
                node = TreeNode.model_validate(
                    dict(
                        zip(
                            ("id", "number", "name", "status", "depth"),
                            (row[0], *row[2:6]),
                            strict=True,
                        )
                    )
                )
                if balances and row[14]:
                    from flo.modules.projects.schemas import TreeBalance

                    node.balance = TreeBalance(
                        reserved=str(row[11]),
                        committed=str(row[12]),
                        actual=str(row[13]),
                        allocated=str(row[6]),
                        consumed=str(row[7]),
                        available=str(row[8]),
                        currency=str(row[9]),
                    )
                    node.consumption_percent = cast(str | None, row[10])
                nodes[node.id] = node
                parent_id = cast(UUID | None, row[1])
                if parent_id in nodes and node.id != project_id:
                    nodes[parent_id].children.append(node)
            return TreeRead(tree=nodes[project_id], truncated=len(rows) > 500)

    def form_fields_new(self, bu_id: UUID, permits: FieldPermits) -> list[FormField]:
        """Fields open for a project created in this unit today."""
        OrgService(self.connection, self.scope).get_unit(bu_id)
        return form_fields(
            self.connection,
            self.scope,
            "project",
            None,
            unit_id=bu_id,
            on=datetime.now(UTC).date(),
            permits=permits,
        )

    def form_fields(self, project_id: UUID, permits: FieldPermits) -> list[FormField]:
        """The project's fields the reader may see, closed ones holding a value included."""
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self._get(project_id)
        return form_fields(
            self.connection,
            self.scope,
            "project",
            DocumentKey(project_id),
            unit_id=cast(UUID, row["bu_id"]),
            on=datetime.now(UTC).date(),
            permits=permits,
        )

    def update(
        self,
        project_id: UUID,
        body: ProjectPatch,
        version: str | None,
        field_permits: FieldPermits | None = None,
    ) -> ProjectRead:
        if version is None:
            raise ProblemError(
                ErrorCode.BAD_REQUEST,
                detail="Supply If-Match with the project version.",
                checks={"problem": "if_match_required"},
            )
        try:
            expected = int(version)
        except ValueError as exc:
            raise ProblemError(
                ErrorCode.BAD_REQUEST, detail="If-Match must contain an integer version."
            ) from exc
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            lock_instance(self.connection, self.scope, "project", project_id)
            before = self._get(project_id, lock=True)
            if before["version"] != expected:
                raise ProblemError(
                    ErrorCode.CONFLICT,
                    detail="The project changed. Reload it and retry your update.",
                    checks={"problem": "stale_version"},
                )
            changes = body.model_dump(exclude_unset=True)
            custom = changes.pop("custom_fields", None) or {}
            budget_set = "budget" in changes
            sponsors_set = changes.get("sponsor_ids") is not None
            changes.pop("sponsor_ids", None)
            requested = changes.pop("budget", None)
            if budget_set or sponsors_set:
                if before["status"] != "draft":
                    raise conflict(
                        "invalid_transition",
                        "Budget and sponsors can change only while the project is a draft.",
                    )
                if budget_set:
                    self._check_budget(
                        None if requested is None else BudgetRequest.model_validate(requested),
                        cast(str, before["currency"]),
                        cast(UUID | None, before["parent_id"]),
                    )
                for sponsor in body.sponsor_ids or []:
                    self._user("sponsor_ids", sponsor)
            if "external_ref" in changes:
                if (
                    before["external_ref"] is not None
                    and changes["external_ref"] != before["external_ref"]
                ):
                    raise external_ref_locked()
                ref = changes["external_ref"]
                if (
                    ref is not None
                    and ref != before["external_ref"]
                    and get_by_external_ref(self.connection, self.scope, ref)
                ):
                    raise external_ref_locked()
            for field in ("name", "owner_id", "health", "percent_complete"):
                if field in changes and changes[field] is None:
                    raise invalid(field, f"{field} cannot be null. Supply a value.")
            for field in ("owner_id", "sponsor_id"):
                if field in changes:
                    self._user(field, cast(UUID | None, changes[field]))
            after = before | changes
            if budget_set:
                after["requested_budget"] = None if requested is None else requested["amount"]
            self._dates(
                cast(date | None, after["planned_start"]), cast(date | None, after["planned_end"])
            )
            if (
                after["actual_start"] is not None
                and after["actual_end"] is not None
                and cast(date, after["actual_end"]) < cast(date, after["actual_start"])
            ):
                raise invalid("actual_end", "Actual end precedes start.")
            try:
                with self.connection.transaction():
                    self.repo.execute(
                        """UPDATE project SET external_ref = %(external_ref)s,
                        name = %(name)s, description = %(description)s,
                        owner_id = %(owner_id)s, sponsor_id = %(sponsor_id)s,
                        planned_start = %(planned_start)s, planned_end = %(planned_end)s,
                        health = %(health)s, percent_complete = %(percent_complete)s,
                        actual_start = %(actual_start)s, actual_end = %(actual_end)s,
                        requested_budget = %(requested_budget)s,
                        version = version + 1 WHERE org_id = %(org_id)s AND id = %(id)s""",
                        after,
                    )
            except psycopg.errors.UniqueViolation as exc:
                if exc.diag.constraint_name != "project_external_ref":
                    raise
                raise external_ref_locked() from exc
            if sponsors_set:
                self.repo.execute(
                    "DELETE FROM project_sponsor WHERE org_id = %(org_id)s AND project_id = %(id)s",
                    {"id": project_id},
                )
                if body.sponsor_ids:
                    apply_sponsors(self.connection, self.scope, project_id, body.sponsor_ids)
                else:
                    self.repo.execute(
                        "UPDATE project SET sponsor_id = NULL "
                        "WHERE org_id = %(org_id)s AND id = %(id)s",
                        {"id": project_id},
                    )
            frozen = before["status"] in CUSTOM_FIELDS_FINAL
            # ponytail: every PATCH of an open project creates the empty custom_field_value row
            # if absent (set_values' ensure_and_lock); one row per project, fine on the 512 MB tier.
            if custom or not frozen:  # D-50: an open project's save re-evaluates its rules
                write_values(
                    self.connection,
                    self.scope,
                    AuditActor(ActorKind.USER, self.actor_id),
                    "project",
                    DocumentKey(project_id),
                    permits=field_permits or _no_field_grants,
                    unit_id=cast(UUID, before["bu_id"]),
                    on=datetime.now(UTC).date(),
                    document_currency=cast(str, before["currency"]),
                    values=custom,
                    creating=False,
                    frozen=frozen,
                )
            record_contributor(
                self.connection, self.scope, "project", project_id, cast(UUID, self.actor_id)
            )
            after = self._get(project_id)
            self._audit("project.update", project_id, before, after)
            return self._read(after)

    def grid_values(self, ids: Sequence[UUID], granted: GrantedScopes) -> ProjectGridValues:
        """Custom grid values of the asked ids the caller could list; the rest are omitted."""
        if not granted:
            return ProjectGridValues(rows=[])
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            visible = {
                row[0]
                for row in self.repo.execute(
                    "SELECT p.id FROM project p WHERE p.org_id = %(org_id)s "
                    f"AND p.id = ANY(%(ids)s) AND {LISTABLE}",
                    {"ids": builtins.list(ids), **_granted_params(granted)},
                ).fetchall()
            }
        listed = [id for id in dict.fromkeys(ids) if id in visible]
        values = grid_values(self.connection, self.scope, "project", listed)
        return ProjectGridValues(rows=[ProjectGridRow(id=id, values=values[id]) for id in listed])

    def list(
        self,
        *,
        q: str = "",
        status: ProjectStatus | None = None,
        bu_id: UUID | None = None,
        sort: ProjectSort = "number",
        direction: Direction = "asc",
        cursor: str | None = None,
        page_size: int = 50,
        group_by: ProjectGroup | None = None,
        balances: bool = False,
        granted: GrantedScopes | None = None,
        cf: str | None = None,
    ) -> ProjectPage:
        # `granted` narrows rows to the caller's units and projects (roll-down already expanded
        # by the resolver); None means the whole organization; an empty grant lists nothing.
        if sort not in ("number", "name", "status", "created_at") or direction not in (
            "asc",
            "desc",
        ):
            raise invalid("sort", "Choose a supported sort and direction.")
        if group_by not in (None, "status", "bu"):
            raise invalid("group_by", "Choose status or business unit grouping.")
        if not 1 <= page_size <= 50:
            raise invalid("page_size", "Page size must be from 1 to 50.")
        custom: builtins.list[FieldFilter] = []
        if cf is not None:
            try:
                custom = CUSTOM_FILTERS.validate_json(cf)
            except ValidationError as exc:
                raise invalid("cf", "Custom field filters are not valid.") from exc
        if group_by is not None:
            sort, direction = "number", "asc"
        key: object = None
        group_key: str | None = None
        cursor_id: UUID | None = None
        if cursor is not None:
            try:
                decoded = json.loads(base64.urlsafe_b64decode(cursor).decode())
                if (
                    decoded["sort"] != sort
                    or decoded["direction"] != direction
                    or decoded.get("group_by") != group_by
                ):
                    raise ValueError("cursor ordering mismatch")
                key = decoded["key"]
                if not isinstance(key, str):
                    raise ValueError("invalid cursor key")
                if sort == "created_at":
                    key = datetime.fromisoformat(key)
                cursor_id = UUID(decoded["id"])
                if group_by is not None:
                    group_key = decoded["group_key"]
                    if not isinstance(group_key, str):
                        raise ValueError("invalid group key")
                    if group_by == "bu":
                        UUID(group_key)
            except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                raise invalid(
                    "cursor", "Invalid cursor. Restart paging with the selected order."
                ) from exc
        if granted is not None and not granted:
            return ProjectPage(total=0, rows=[], next_cursor=None)
        cf_ids = (
            filter_documents(self.connection, self.scope, "project", custom) if custom else None
        )
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            prefix = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
            params = {
                "q": prefix,
                "status": status,
                "bu_id": bu_id,
                "key": key,
                "group_key": group_key,
                "cursor_id": cursor_id,
                "limit": page_size + 1,
                "cf_ids": cf_ids,
                **_granted_params(granted),
            }
            filters = f"""p.org_id = %(org_id)s
                AND (p.number ILIKE %(q)s OR p.name ILIKE %(q)s)
                AND (%(status)s::text IS NULL OR p.status = %(status)s)
                AND (%(bu_id)s::uuid IS NULL OR p.bu_id = %(bu_id)s)
                AND (%(cf_ids)s::uuid[] IS NULL OR p.id = ANY(%(cf_ids)s::uuid[]))
                AND {LISTABLE}"""
            count = self.repo.execute(
                "SELECT count(*) FROM project p WHERE " + filters, params
            ).fetchone()
            assert count is not None
            boundary = ""
            group_column = "p.status" if group_by == "status" else "p.bu_id"
            if cursor_id is not None:
                if group_by is not None:
                    # Explicit disjunction preserves runs, including tied numbers.
                    boundary = (
                        f" AND ({group_column} > %(group_key)s OR "
                        f"({group_column} = %(group_key)s AND p.number > %(key)s) OR "
                        f"({group_column} = %(group_key)s AND p.number = %(key)s "
                        "AND p.id > %(cursor_id)s))"
                    )
                else:
                    comparator = ">" if direction == "asc" else "<"
                    boundary = f" AND (p.{sort}, p.id) {comparator} (%(key)s, %(cursor_id)s)"
            order = (
                f"{group_column}, p.number, p.id"
                if group_by is not None
                else f"p.{sort} {direction}, p.id {direction}"
            )
            projection = ", ".join("p." + f for f in FIELDS)
            amounts = (
                "b.allocated::text, b.available::text" if balances else "NULL::text, NULL::text"
            )
            rows = self.repo.execute(
                f"SELECT {projection}, u.name, {amounts}, COALESCE((SELECT array_agg(s.user_id "
                "ORDER BY s.user_id) FROM project_sponsor s WHERE s.org_id = p.org_id "
                "AND s.project_id = p.id), '{}') FROM project p "
                "LEFT JOIN org_unit u ON u.org_id = p.org_id AND u.id = p.bu_id "
                "LEFT JOIN project_balance b ON b.org_id = p.org_id AND b.project_id = p.id "
                "WHERE " + filters + boundary + f" ORDER BY {order} LIMIT %(limit)s",
                params,
            ).fetchall()
            fields = (*FIELDS, "bu_name", "allocated", "available", "sponsors")
            dicts = [dict(zip(fields, row, strict=True)) for row in rows[:page_size]]
            # One query each for the whole page, never one per row.
            conn = cast(IdentityAuthorizationConnection, self.connection)
            owners = [cast(UUID, d["owner_id"]) for d in dicts]
            emails, names = emails_by_id(conn, owners), names_by_id(conn, owners)
            records = [
                self._with_codes(
                    ProjectRead.model_validate(
                        with_variance(
                            {k: v for k, v in d.items() if k != "sponsors"}
                            | {
                                # Sponsors ride in the page query; a project that predates
                                # sponsor lists falls back to its `sponsor_id`.
                                "sponsor_ids": d["sponsors"]
                                or ([d["sponsor_id"]] if d["sponsor_id"] else []),
                                "owner_name": names.get(cast(UUID, d["owner_id"])),
                                "owner_email": emails.get(cast(UUID, d["owner_id"])),
                            }
                        )
                    )
                )
                for d in dicts
            ]
            next_cursor = None
            if len(rows) > page_size:
                last = records[-1]
                next_cursor = base64.urlsafe_b64encode(
                    json.dumps(
                        {
                            "sort": sort,
                            "direction": direction,
                            "id": str(last.id),
                            "key": str(getattr(last, sort)),
                            "group_by": group_by,
                            "group_key": str(last.status if group_by == "status" else last.bu_id),
                        }
                    ).encode()
                ).decode()
            return ProjectPage(rows=records, total=int(str(count[0])), next_cursor=next_cursor)


def create_generated_project(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    *,
    settings: Settings | None,
    actor_id: UUID,
    parent_id: UUID | None,
    bu_id: UUID,
    name: str,
    description: str,
    department_code: str,
    ledger_account_code: str,
    currency: str,
    owner_id: UUID,
    planned_end: date | None,
    generated_by_requisition_id: UUID | None,
    reason: str,
    source_requisition_id: UUID | None = None,
) -> ProjectRead:
    """Born active: the requisition's approval is the project's approval (E09-S06)."""
    body = ProjectCreate(
        bu_id=bu_id,
        parent_id=parent_id,
        name=name,
        description=description,
        department_code=department_code,
        ledger_account_code=ledger_account_code,
        currency=currency,
        planned_end=planned_end,
        owner_id=owner_id,
    )
    return ProjectService(connection, scope, actor_id, settings).create_generated(
        body,
        generated_by_requisition_id=generated_by_requisition_id,
        source_requisition_id=source_requisition_id,
        reason=reason,
    )


def apply_sponsors(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    user_ids: list[UUID],
) -> None:
    """Carry a Project Request's sponsors to its project; `sponsor_id` keeps the first."""
    if not user_ids:
        return
    repo = ProjectService(connection, scope).repo
    for user_id in user_ids:
        repo.execute(
            "INSERT INTO project_sponsor(org_id, project_id, user_id) "
            "VALUES (%(org_id)s, %(id)s, %(user)s) ON CONFLICT DO NOTHING",
            {"id": project_id, "user": user_id},
        )
    repo.execute(
        "UPDATE project SET sponsor_id = %(user)s WHERE org_id = %(org_id)s AND id = %(id)s",
        {"id": project_id, "user": user_ids[0]},
    )


def abandon_requested(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    *,
    reason: str,
    actor_id: UUID | None,
    system_actor: str | None = None,
) -> bool:
    """Abandon the project a Project Request created after the request stopped (D-M2-22).

    Like `abandon_generated`, but the allocation stays (it is reported apart as Abandoned) and
    the stopping request, still open while this runs, does not count against the closing rule.
    """
    return _abandon(
        connection,
        scope,
        project_id,
        reason,
        actor_id,
        system_actor,
        own_open_documents=1,
        action="project.abandon",
    )


def abandon_generated(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    *,
    reason: str,
    actor_id: UUID | None,
    system_actor: str | None = None,
) -> bool:
    """Abandon a requisition-generated sub-project after its requisition stopped (E09-S07).

    A system consequence, so no `project.complete` grant; the closing rule still applies and
    the sub-project must hold nothing. Returns False when it was no longer open to abandon.
    """
    return _abandon(connection, scope, project_id, reason, actor_id, system_actor)


def _abandon(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    reason: str,
    actor_id: UUID | None,
    system_actor: str | None,
    own_open_documents: int = 0,
    action: str = "project.transition",
) -> bool:
    with tenant_transaction(cast(RlsSession, connection), scope):
        service = ProjectService(connection, scope, actor_id)
        lifecycle = Lifecycle(service.repo, actor_id)
        before, blocked = lifecycle.snapshot(project_id, for_update=True)
        if before["status"] not in ("active", "deferred"):
            return False
        blocked["open_documents"] = cast(int, blocked["open_documents"]) - own_open_documents
        blocker = blocked_by_holdings(blocked, False, lambda _permission: False, "")
        if blocker is not None:
            raise blocker
        lifecycle.write(
            before,
            blocked,
            TransitionCreate(to="abandoned", reason=reason),
            system_actor=system_actor,
        )
        after = service._get(project_id)
        audit_event(
            cast(AuditConnection, connection),
            scope,
            actor=AuditActor(ActorKind.JOB if system_actor else ActorKind.USER, actor_id),
            action=action,
            target_type="project",
            target_id=project_id,
            outcome=Outcome.SUCCESS,
            before=before,
            after=after
            | {"reason": reason, "blocked_by": blocked}
            | ({"source": "requisition"} if own_open_documents else {}),
            after_fields=(
                *after,
                "reason",
                "blocked_by",
                *(("source",) if own_open_documents else ()),
            ),
        )
        return True


def generated_for(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, requisition_id: UUID
) -> ProjectRef | None:
    from flo.modules.projects.hierarchy import FIELDS as REF_FIELDS

    with tenant_transaction(cast(RlsSession, connection), scope):
        row = (
            ProjectRepository(connection, scope)
            .execute(
                f"SELECT {', '.join(REF_FIELDS)} FROM project WHERE org_id=%(org_id)s "
                "AND generated_by_requisition_id=%(id)s AND status<>'deleted'",
                {"id": requisition_id},
            )
            .fetchone()
        )
        return ProjectRef.model_validate(dict(zip(REF_FIELDS, row, strict=True))) if row else None


def requested_for(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, requisition_id: UUID
) -> UUID | None:
    """The project a Project Request's approval created (not a generated sub-project)."""
    with tenant_transaction(cast(RlsSession, connection), scope):
        row = (
            ProjectRepository(connection, scope)
            .execute(
                "SELECT id FROM project WHERE org_id=%(org_id)s AND source_requisition_id=%(id)s "
                "AND generated_by_requisition_id IS NULL",
                {"id": requisition_id},
            )
            .fetchone()
        )
        return cast(UUID, row[0]) if row else None


def get_status(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, project_id: UUID
) -> str:
    """Read-only entry point for funding checks."""
    return ProjectService(connection, scope).get_status(project_id)


def ancestors(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, project_id: UUID
) -> list[ProjectRef]:
    return ProjectService(connection, scope).ancestors(project_id)


def descendants(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    include_self: bool = True,
) -> list[ProjectRef]:
    return ProjectService(connection, scope).descendants(project_id, include_self)


def lowest_common_ancestor(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, a: UUID, b: UUID
) -> ProjectRef | None:
    return ProjectService(connection, scope).lowest_common_ancestor(a, b)


def path_between(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, a: UUID, b: UUID
) -> PathRead:
    return ProjectService(connection, scope).path_between(a, b)


def depth_of(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, project_id: UUID
) -> int:
    return ProjectService(connection, scope).depth_of(project_id)


def assert_posting_allowed(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    project_id: UUID,
    entry_type: str,
    bucket: str,
    amount: Decimal,
) -> None:
    """Caller holds the balance lock; releases/reversals and outgoing funds remain usable."""
    status = get_status(connection, scope, project_id)
    if entry_type in {"release", "reversal"}:
        return
    allowed = (
        (bucket == "allocated" and (amount < 0 or status in {"draft", "active"}))
        or (bucket in {"reserved", "committed"} and status == "active")
        or (bucket == "actual" and status in {"active", "deferred"})
    )
    if not allowed:
        raise conflict(
            "posting_not_allowed",
            (
                f"A {entry_type} posting to {bucket} is not allowed while the project is {status}. "
                "Use an eligible project or release/reverse an existing entry."
            ),
        )


def risk_indicators(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, project_id: UUID
) -> RiskIndicatorsRead:
    return compute_risk_indicators(ProjectRepository(connection, scope), project_id)


def external_ref_locked() -> ProblemError:
    return ProblemError(
        ErrorCode.CONFLICT,
        detail="This external reference is already set or in use. Keep its existing identity.",
        checks={"problem": "external_ref_locked"},
    )


def get_by_external_ref(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, ref: str
) -> ProjectRead | None:
    with tenant_transaction(cast(RlsSession, connection), scope):
        row = (
            ProjectRepository(connection, scope)
            .execute(
                f"SELECT {COLUMNS} FROM project WHERE org_id=%(org_id)s AND external_ref=%(ref)s "
                "AND status<>'deleted'",
                {"ref": ref},
            )
            .fetchone()
        )
        return (
            ProjectRead.model_validate(with_variance(dict(zip(FIELDS, row, strict=True))))
            if row
            else None
        )


__all__ = [
    "register_open_document_counter",
    "unregister_open_document_counter",
    "ProjectService",
    "get_status",
    "ancestors",
    "descendants",
    "lowest_common_ancestor",
    "path_between",
    "depth_of",
    "assert_posting_allowed",
    "risk_indicators",
    "get_by_external_ref",
    "is_requisition_generated",
    "create_generated_project",
    "generated_for",
    "abandon_generated",
    "abandon_requested",
    "requested_for",
    "apply_sponsors",
]


def is_requisition_generated(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, project_id: UUID
) -> bool:
    return ProjectService(connection, scope).get(project_id).generated_by_requisition_id is not None
