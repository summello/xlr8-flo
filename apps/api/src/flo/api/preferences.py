"""The caller's own grid preferences (E17-S06); never another person's, never audited."""

from typing import Annotated, cast

from fastapi import APIRouter, Depends, Path, Request

from flo.api.org import Connection
from flo.kernel.authz import held, require_member
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import current_scope
from flo.modules.identity.schemas import GridPreferences, GridPreferencesRead, OnboardingTour
from flo.modules.identity.service import (
    TOUR_PERMISSIONS,
    IdentityAuthorizationConnection,
    grid_preference_get,
    grid_preference_put,
    tour_steps,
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


@router.get("/onboarding-tour", response_model=OnboardingTour)
def get_onboarding_tour(
    request: Request, user: Annotated[IdentityId, Depends(require_member())]
) -> OnboardingTour:
    """Tour steps for what the caller holds in the session's organization; display only."""
    return OnboardingTour(steps=tour_steps(held(request, TOUR_PERMISSIONS)))
