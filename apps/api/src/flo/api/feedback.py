"""In-app feedback: the caller's tenant and identity come from the session, never the body."""

from typing import Annotated

from fastapi import APIRouter, Depends

from flo.api.org import Connection
from flo.kernel.authz import require_member
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import current_scope
from flo.modules.support import service
from flo.modules.support.schemas import FeedbackRead, FeedbackWrite

router = APIRouter(prefix="/api/v1", tags=["support"])
Member = Annotated[IdentityId, Depends(require_member())]


@router.post("/feedback", response_model=FeedbackRead, status_code=201)
def create_route(body: FeedbackWrite, user: Member, connection: Connection) -> FeedbackRead:
    return service.create_feedback(connection, current_scope(), user, body)
