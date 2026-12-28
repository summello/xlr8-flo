"""Give a vendor change a revision and the open business counted at its request (E30-S12).

Revision ID: 20261225_0153
Revises: 20261225_0150

A waiting change starts at revision 1, the version its approval already names, so it can still be
decided. Its counts stay null: nobody counted them when it was requested. Downgrade drops the three
columns and keeps every change.
"""

from __future__ import annotations

from typing import Protocol

revision = "20261225_0153"
down_revision = "20261225_0150"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
ALTER TABLE vendor_change
    ADD COLUMN revision integer NOT NULL DEFAULT 1 CHECK (revision > 0),
    ADD COLUMN open_rfqs integer CHECK (open_rfqs >= 0),
    ADD COLUMN issued_purchase_orders integer CHECK (issued_purchase_orders >= 0);
"""

DOWNGRADE_SQL = """
ALTER TABLE vendor_change
    DROP COLUMN issued_purchase_orders,
    DROP COLUMN open_rfqs,
    DROP COLUMN revision;
"""


def upgrade(connection: MigrationConnection) -> None:
    """Add the revision and the two counts."""

    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    """Drop them; every change is kept."""

    connection.execute(DOWNGRADE_SQL)
