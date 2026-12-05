"""The caller's own grid preferences (E17-S06); never another person's, never audited."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Path

from flo.api.org import Connection
from flo.kernel.authz import require_member
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import current_scope
from flo.modules.identity.schemas import GridPreferences, GridPreferencesRead
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    grid_preference_get,
    grid_preference_put,
)

router = APIRouter(prefix="/api/v1/me", tags=["preferences"])
GridId = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")]


@router.get("/grid-preferences/{grid_id}", response_model=GridPreferencesRead)
def get_grid_preferences(
    grid_id: GridId,
    user: Annotated[IdentityId, Depends(require_member())],
    connection: Connection,
) -> GridPreferencesRead:
    found = grid_preference_get(
        cast(IdentityAuthorizationConnection, connection), current_scope(), user, grid_id
    )
    return GridPreferencesRead(
        grid_id=grid_id, preferences=found or GridPreferences(), stored=found is not None
    )


@router.put("/grid-preferences/{grid_id}", response_model=GridPreferencesRead)
def put_grid_preferences(
    grid_id: GridId,
    body: GridPreferences,
    user: Annotated[IdentityId, Depends(require_member())],
    connection: Connection,
) -> GridPreferencesRead:
    saved = grid_preference_put(
        cast(IdentityAuthorizationConnection, connection), current_scope(), user, grid_id, body
    )
    return GridPreferencesRead(grid_id=grid_id, preferences=saved)
