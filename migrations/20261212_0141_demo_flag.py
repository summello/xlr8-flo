"""Mark the demo tenant on the global organization registry (E18-S09, TEN-011).

Revision ID: 20261212_0141
Revises: 20261212_0140
"""

from __future__ import annotations

from typing import Protocol

revision = "20261212_0141"
down_revision = "20261212_0140"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(
        "ALTER TABLE organization_code ADD COLUMN is_demo boolean NOT NULL DEFAULT false"
    )


def downgrade(connection: MigrationConnection) -> None:
    connection.execute("ALTER TABLE organization_code DROP COLUMN is_demo")
