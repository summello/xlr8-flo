"""The closed, code-defined event catalogue. Adding an event needs no migration."""

from dataclasses import dataclass
from typing import Literal

Channel = Literal["in_app", "email"]
BOTH: frozenset[Channel] = frozenset({"in_app", "email"})
IN_APP: frozenset[Channel] = frozenset({"in_app"})
EMAIL: frozenset[Channel] = frozenset({"email"})


@dataclass(frozen=True)
class Event:
    name: str
    category: str
    label: str
    offered: frozenset[Channel]
    locked: bool = False
    template: str | None = None


# ponytail: every event added here is in-app only until E17-S03 digests email (Resend 100/day).
CATALOGUE: tuple[Event, ...] = (
    Event("approval.outcome", "approval", "Approval Decided", BOTH, template="approval-outcome-v1"),
    Event(
        "approval.reminder", "due_date", "Approval Reminder", EMAIL, template="approval-digest-v1"
    ),
    Event(
        "vendor_document.expiry",
        "document_expiry",
        "Vendor Document Expiry",
        EMAIL,
        template="vendor-document-expiry-v1",
    ),
    Event(
        "import.finished", "import_export", "Import Finished", BOTH, template="import-finished-v1"
    ),
    Event("import.failed", "import_export", "Import Failed", BOTH, template="import-failed-v1"),
    Event("project.risk_high", "project_risk", "High Project Risk", IN_APP),
    Event("purchase_order.issued", "approval", "Purchase Order Issued", IN_APP),
    Event(
        "purchase_order.transmission_failed",
        "failed_transmission",
        "Purchase Order Not Delivered",
        IN_APP,
    ),
    Event("requisition.lines_cancelled", "approval", "Lines Cancelled: No Priced Quote", IN_APP),
    Event(
        "security.password_reset",
        "security",
        "Password Reset",
        EMAIL,
        locked=True,
        template="password-reset-v1",
    ),
)
BY_NAME: dict[str, Event] = {e.name: e for e in CATALOGUE}
