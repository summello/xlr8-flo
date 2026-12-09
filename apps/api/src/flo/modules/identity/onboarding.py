"""Which onboarding tour steps a person is offered (E17-S08). Display only: it grants nothing."""

from typing import Literal

TourStep = Literal[
    "welcome", "terms", "request", "approve", "plan", "source", "order", "administer", "finish"
]

# Fixed order; an empty tuple means everyone. A step shows when any listed code is held.
TOUR_STEPS: tuple[tuple[TourStep, tuple[str, ...]], ...] = (
    ("welcome", ()),
    ("terms", ()),
    ("request", ("requisition.create", "project_request.create")),
    (
        "approve",
        ("requisition.approve", "project.approve", "purchase_order.approve", "vendor.approve"),
    ),
    ("plan", ("project.create",)),
    ("source", ("rfq.create",)),
    ("order", ("purchase_order.create",)),
    ("administer", ("organization.admin", "workflow.manage")),
    ("finish", ()),
)

TOUR_PERMISSIONS = tuple(code for _, codes in TOUR_STEPS for code in codes)


def tour_steps(held: frozenset[str]) -> list[TourStep]:
    return [step for step, codes in TOUR_STEPS if not codes or held.intersection(codes)]
