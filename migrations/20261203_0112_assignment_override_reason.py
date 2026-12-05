"""The audited reason of a FIFO override, on the append-only assignment (E14-S09)."""

from typing import Protocol

revision = "20261203_0112"
down_revision = "20261203_0111"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
ALTER TABLE stock_assignment ADD COLUMN override_reason text
 CHECK (override_reason IS NULL OR char_length(btrim(override_reason)) BETWEEN 10 AND 500);
"""

DOWNGRADE_SQL = "ALTER TABLE stock_assignment DROP COLUMN override_reason;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    # irreversible: down drops the override reasons; the audit log keeps them.
    connection.execute(DOWNGRADE_SQL)
