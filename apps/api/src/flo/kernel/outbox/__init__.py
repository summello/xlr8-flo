"""Transactional external-effect handoff and delivery."""

from flo.kernel.outbox.dispatcher import (
    OutboxDispatcher,
    OutboxSummary,
    PermanentOutboxError,
    TransientOutboxError,
    email_handler,
)
from flo.kernel.outbox.store import (
    IdentityOutboxStore,
    OutboxRecord,
    OutboxState,
    OutboxStore,
    SignupOutboxStore,
)

__all__ = [
    "IdentityOutboxStore",
    "SignupOutboxStore",
    "OutboxDispatcher",
    "OutboxRecord",
    "OutboxState",
    "OutboxStore",
    "OutboxSummary",
    "PermanentOutboxError",
    "TransientOutboxError",
    "email_handler",
]
