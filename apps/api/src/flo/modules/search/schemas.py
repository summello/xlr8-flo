"""Global search contracts. A hit carries identity only: no amount, score or total."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal
from uuid import UUID

from pydantic import BaseModel

from flo.kernel.authz import GrantedScopes
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError

type SearchType = Literal["project", "requisition", "rfq", "purchase_order", "vendor"]


class SearchHit(BaseModel):
    id: UUID
    number: str
    label: str
    status: str


class SearchGroup(BaseModel):
    type: SearchType
    hits: list[SearchHit]
    more: bool  # more visible matches exist


class SearchResult(BaseModel):
    q: str
    groups: list[SearchGroup]  # always all five, in SearchType order


@dataclass(frozen=True)
class SearchGrants:
    projects: GrantedScopes
    requisitions: GrantedScopes
    rfqs: GrantedScopes
    orders: GrantedScopes
    vendors: GrantedScopes


def invalid(field: str, message: str) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=field, message=message),),
        checks={"problem": "invalid_search"},
    )
