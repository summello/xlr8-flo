"""Merge, sort and page the three modules' deleted drafts; route a restore to its owner."""

import base64
import json
from datetime import UTC, datetime
from typing import Protocol, cast, get_args
from uuid import UUID

import psycopg

from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.service import WorkflowService
from flo.modules.bin.schemas import BinItem, BinPage, BinRestored, BinType
from flo.modules.identity.service import IdentityAuthorizationConnection, emails_by_id, names_by_id
from flo.modules.projects.service import ProjectService
from flo.modules.requisitions.service import RequisitionService

PAGE_SIZE = 50
_UNKNOWN = datetime.min.replace(tzinfo=UTC)  # rows deleted before E30-S03 sort last


class _Listing(Protocol):
    def list_deleted(
        self, granted: GrantedScopes, after: tuple[str, str, UUID, int] | None, limit: int
    ) -> list[dict[str, object]]: ...


def _invalid(field: str, message: str) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=field, message=message),),
    )


def _key(row: dict[str, object]) -> tuple[datetime, str, UUID, int]:
    return (
        cast(datetime | None, row["deleted_at"]) or _UNKNOWN,
        cast(str, row["type"]),
        cast(UUID, row["id"]),
        cast(int | None, row["workflow_version"]) or 0,
    )


def _decode(cursor: str) -> tuple[str, str, UUID, int]:
    try:
        at, kind, id, version = json.loads(base64.urlsafe_b64decode(cursor).decode())
        if at != "-infinity":
            at = datetime.fromisoformat(at).isoformat()
        if kind not in get_args(BinType) or type(version) is not int:
            raise ValueError("not a Bin cursor")
        if not 0 <= version <= 2_147_483_647:
            raise ValueError("version out of range")
        return at, kind, UUID(id), version
    except (ValueError, TypeError, AttributeError) as exc:
        raise _invalid("cursor", "Invalid cursor. Restart paging.") from exc


class BinService:
    def __init__(
        self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope, actor_id: UUID
    ) -> None:
        self.connection, self.scope, self.actor_id = connection, scope, actor_id

    def list(
        self,
        granted: dict[BinType, GrantedScopes],
        cursor: str | None,
        page_size: int = PAGE_SIZE,
    ) -> BinPage:
        """`granted` holds only the types asked for; a type held nowhere is not queried."""
        after = None if cursor is None else _decode(cursor)
        owners: dict[BinType, _Listing] = {
            "requisition": RequisitionService(self.connection, self.scope),
            "project": ProjectService(self.connection, self.scope),
            "workflow_version": WorkflowService(self.connection, self.scope),
        }
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            rows = sorted(
                (
                    row
                    for kind, scopes in granted.items()
                    if scopes
                    for row in owners[kind].list_deleted(scopes, after, page_size + 1)
                ),
                key=_key,
                reverse=True,
            )
            page = rows[:page_size]
            ids = [cast(UUID, r["deleted_by"]) for r in page if r["deleted_by"] is not None]
            conn = cast(IdentityAuthorizationConnection, self.connection)
            named = {id: name for id, name in names_by_id(conn, ids).items() if name}
            people = emails_by_id(conn, ids) | named
        next_cursor = None
        if len(rows) > page_size:
            at, kind, id, version = _key(page[-1])
            stamp = "-infinity" if at == _UNKNOWN else at.isoformat()
            next_cursor = base64.urlsafe_b64encode(
                json.dumps([stamp, kind, str(id), version]).encode()
            ).decode()
        return BinPage(
            rows=[
                BinItem.model_validate(
                    row | {"deleted_by_name": people.get(cast(UUID, row["deleted_by"]))}
                )
                for row in page
            ],
            next_cursor=next_cursor,
        )

    def restore(
        self, kind: BinType, id: UUID, workflow_version: int | None, if_match: str | None
    ) -> BinRestored:
        if (kind == "workflow_version") != (workflow_version is not None):
            raise _invalid(
                "workflow_version",
                "Name the workflow version for a workflow draft, and only for one.",
            )
        if if_match is None:
            raise ProblemError(
                ErrorCode.BAD_REQUEST, detail="Supply If-Match with the record version."
            )
        try:
            expected = int(if_match.strip('"'))
        except ValueError as exc:
            raise ProblemError(
                ErrorCode.BAD_REQUEST, detail="If-Match must contain an integer version."
            ) from exc
        retired = False
        if workflow_version is not None:
            retired = WorkflowService(self.connection, self.scope, self.actor_id).restore(
                id, workflow_version, expected
            )
        elif kind == "project":
            ProjectService(self.connection, self.scope, self.actor_id).restore(id, expected)
        else:
            RequisitionService(self.connection, self.scope, self.actor_id).restore(id, expected)
        return BinRestored(
            type=kind, id=id, workflow_version=workflow_version, workflow_retired=retired
        )
