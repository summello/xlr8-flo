"""Tenant suspension: when it started and how long reads stay open (E18-S06, TEN-007, D-69).

Revision ID: 20261215_0145
Revises: 20261212_0144
"""

from flo.kernel.migrate import MigrationConnection

revision = "20261215_0145"
down_revision = "20261212_0144"

UPGRADE_SQL = """
ALTER TABLE organization_code
 ADD COLUMN suspended_at timestamptz,
 ADD COLUMN suspension_grace_days integer NOT NULL DEFAULT 30
 CHECK (suspension_grace_days BETWEEN 0 AND 3650);
"""

# irreversible: suspension state is discarded; every tenant returns to active.
DOWNGRADE_SQL = """
ALTER TABLE organization_code
 DROP COLUMN suspension_grace_days,
 DROP COLUMN suspended_at;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
