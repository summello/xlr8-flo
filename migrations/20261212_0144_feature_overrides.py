"""Per-tenant feature flags (E20-S04, SUP-004).

Revision ID: 20261212_0144
Revises: 20261212_0143
"""

from flo.kernel.migrate import MigrationConnection

revision = "20261212_0144"
down_revision = "20261212_0143"

UPGRADE_SQL = """
ALTER TABLE organization_code
 ADD COLUMN feature_overrides jsonb NOT NULL DEFAULT '{}'
 CHECK (jsonb_typeof(feature_overrides) = 'object');
"""

# irreversible: operator-set flags are discarded; every tenant returns to the defaults.
DOWNGRADE_SQL = "ALTER TABLE organization_code DROP COLUMN feature_overrides;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
