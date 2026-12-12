"""Tenant withdrawal tombstone (E18-S01, TEN-002)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261209_0134"
down_revision = "20261203_0133"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute("ALTER TABLE organization ADD COLUMN withdrawn_at timestamptz")


def downgrade(connection: MigrationConnection) -> None:
    connection.execute("ALTER TABLE organization DROP COLUMN withdrawn_at")
