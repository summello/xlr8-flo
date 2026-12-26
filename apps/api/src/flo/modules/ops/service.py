"""What other modules may ask of platform operations."""

from __future__ import annotations

from typing import Any

import psycopg

from flo.modules.ops.quota import STALE_AFTER
from flo.modules.ops.retention_map import (
    APPEND_ONLY,
    BACKUP_RETENTION_DAYS,
    BY_SERVICE,
    DELETE,
    IDENTITY_COLUMNS,
    KEPT_ATTACHMENTS,
    PO_ISSUED,
    RETAIN,
    RETENTION,
    Deidentify,
    audit_tables,
)

__all__ = [
    "APPEND_ONLY",
    "BACKUP_RETENTION_DAYS",
    "BY_SERVICE",
    "DELETE",
    "IDENTITY_COLUMNS",
    "KEPT_ATTACHMENTS",
    "PO_ISSUED",
    "RETAIN",
    "RETENTION",
    "Deidentify",
    "audit_tables",
    "uploads_paused",
]


def uploads_paused(connection: psycopg.Connection[Any]) -> bool:
    """True when a fresh reading puts attachment storage at its plan limit (not the trigger).

    Fails open: a missing row, an unmeasured, failed or stale reading never pauses uploads.
    """

    return (
        connection.execute(
            "SELECT 1 FROM platform_quota_state "
            "WHERE metric IN ('r2_storage', 'neon_storage') AND current >= limit_value "
            "AND error IS NULL AND measured_at >= now() - %s",
            (STALE_AFTER,),
        ).fetchone()
        is not None
    )
