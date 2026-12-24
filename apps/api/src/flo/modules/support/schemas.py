from datetime import datetime
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints


class FeedbackWrite(BaseModel):
    model_config = ConfigDict(extra="forbid")
    message: Annotated[str, StringConstraints(min_length=1, max_length=2000)]
    # The pathname only: a query string can carry search terms or filters (business data).
    route: Annotated[str, StringConstraints(max_length=512, pattern=r"^/[^?#]*$")]
    correlation_id: Annotated[str | None, StringConstraints(pattern=r"^[A-Za-z0-9-]{1,64}$")] = None


class FeedbackRead(BaseModel):
    id: UUID
    created_at: datetime


class FeedbackReport(BaseModel):
    """Operator view: no person identifier."""

    org_code: str
    route: str
    correlation_id: str | None
    message: str
    created_at: datetime
