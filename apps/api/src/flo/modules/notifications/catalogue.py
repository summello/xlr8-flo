"""The closed, code-defined event catalogue. Adding an event needs no migration."""

import re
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
    # The only top-level keys a caller may pass in `context` (AUD-006). `link` is set by notify.
    context_keys: frozenset[str] = frozenset()


CATALOGUE: tuple[Event, ...] = (
    Event(
        "approval.outcome",
        "approval",
        "Approval Decided",
        BOTH,
        template="approval-outcome-v1",
        context_keys=frozenset({"document_type", "number", "outcome"}),
    ),
    Event(
        "approval.reminder",
        "due_date",
        "Approval Reminder",
        EMAIL,
        template="approval-digest-v1",
        context_keys=frozenset({"items"}),
    ),
    Event(
        "vendor_document.expiry",
        "document_expiry",
        "Vendor Document Expiry",
        EMAIL,
        template="vendor-document-expiry-v1",
        context_keys=frozenset({"items"}),
    ),
    Event(
        "import.finished",
        "import_export",
        "Import Finished",
        BOTH,
        template="import-finished-v1",
        context_keys=frozenset({"template", "counts", "batch_id"}),
    ),
    Event(
        "import.failed",
        "import_export",
        "Import Failed",
        BOTH,
        template="import-failed-v1",
        context_keys=frozenset({"template", "counts", "batch_id"}),
    ),
    Event(
        "report.export.ready",
        "import_export",
        "Export Ready",
        IN_APP,
        context_keys=frozenset({"export_id", "format"}),
    ),
    Event(
        "report.export.failed",
        "import_export",
        "Export Failed",
        IN_APP,
        context_keys=frozenset({"export_id", "format"}),
    ),
    Event(
        "tenant.export.ready",
        "import_export",
        "Data Export Ready",
        IN_APP,
        context_keys=frozenset({"export_id"}),
    ),
    Event(
        "tenant.export.failed",
        "import_export",
        "Data Export Failed",
        IN_APP,
        context_keys=frozenset({"export_id"}),
    ),
    Event("project.risk_high", "project_risk", "High Project Risk", IN_APP),
    Event("purchase_order.issued", "approval", "Purchase Order Issued", IN_APP),
    Event(
        "purchase_order.transmission_failed",
        "failed_transmission",
        "Purchase Order Not Delivered",
        IN_APP,
    ),
    Event("requisition.lines_cancelled", "approval", "Lines Cancelled: No Priced Quote", IN_APP),
    Event("note.mentioned", "collaboration", "Mentioned in a Note", BOTH),
    Event("attachment.quarantined", "collaboration", "Attachment Quarantined", IN_APP),
    Event("note.added", "collaboration", "New Note on a Followed Document", BOTH),
    Event(
        "security.password_reset",
        "security",
        "Password Reset",
        EMAIL,
        locked=True,
        template="password-reset-v1",
        context_keys=frozenset({"reset_url", "expires_minutes"}),
    ),
    Event(
        "security.signup_verify",
        "security",
        "Sign-Up Verification",
        EMAIL,
        locked=True,
        template="signup-verify-v1",
        context_keys=frozenset({"verify_url", "expires_hours"}),
    ),
    Event(
        "security.signup_existing",
        "security",
        "Sign-Up Attempt on Your Account",
        EMAIL,
        locked=True,
        template="signup-existing-v1",
        context_keys=frozenset({"sign_in_url"}),
    ),
    Event(
        "security.google_connected",
        "security",
        "Google Sign-In Connected",
        EMAIL,
        locked=True,
        template="google-connected-v1",
        context_keys=frozenset({"sign_in_url"}),
    ),
    Event(
        "security.google_disconnected",
        "security",
        "Google Sign-In Disconnected",
        EMAIL,
        locked=True,
        template="google-disconnected-v1",
        context_keys=frozenset({"sign_in_url"}),
    ),
    Event(
        "security.assistant_connected",
        "security",
        "AI Assistant Connected",
        EMAIL,
        locked=True,
        template="assistant-connected-v1",
        context_keys=frozenset({"client_name", "client_host", "sign_in_url"}),
    ),
    Event(
        "account.trial_ending",
        "account",
        "Your Trial Is Ending",
        EMAIL,
        locked=True,
        template="trial-ending-v1",
        context_keys=frozenset({"days_left", "ends_on"}),
    ),
    Event(
        "account.trial_ended",
        "account",
        "Your Trial Has Ended",
        EMAIL,
        locked=True,
        template="trial-ended-v1",
        context_keys=frozenset({"read_until", "delete_on"}),
    ),
    Event(
        "account.trial_deletion",
        "account",
        "Your Trial Data Will Be Deleted",
        EMAIL,
        locked=True,
        template="trial-deletion-v1",
        context_keys=frozenset({"delete_on"}),
    ),
)
BY_NAME: dict[str, Event] = {e.name: e for e in CATALOGUE}

_UUID = "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"

# The only SPA pages a notification may point at, each with the API route the page loads: that
# route's guard authorizes the click. Production reads the pattern; tests and the ops doc the path.
LINK_TARGETS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(f"^{page}$"), api)
    for page, api in (
        (f"/requisitions/{_UUID}", "/api/v1/requisitions/{id}"),
        (f"/projects/{_UUID}", "/api/v1/projects/{id}"),
        (f"/purchase-orders/{_UUID}", "/api/v1/purchase-orders/{id}"),
        (f"/sourcing/rfqs/{_UUID}", "/api/v1/sourcing/rfqs/{id}"),
        (f"/vendors/{_UUID}", "/api/v1/vendors/{id}"),
        ("/projects", "/api/v1/projects"),
        ("/approvals", "/api/v1/approvals/tasks"),
        ("/reporting/exports", "/api/v1/reporting/exports"),
        ("/settings/data-export", "/api/v1/organization/export"),
        ("/", ""),
    )
)
