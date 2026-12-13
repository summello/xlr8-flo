"""Latest free-tier headroom reading per metric (E19-S06, OPS-001)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261212_0139"
down_revision = "20261211_0137"

# Platform table: no org_id, no RLS (like organization_code). A latest-value cache, not history.
UPGRADE_SQL = """
CREATE TABLE platform_quota_state (
 metric text PRIMARY KEY,
 current numeric(20,2),
 trigger_value numeric(20,2) NOT NULL,
 limit_value numeric(20,2) NOT NULL,
 unit text NOT NULL,
 share_percent numeric(7,2),
 step smallint NOT NULL DEFAULT 0 CHECK (step IN (0,60,80,90,100)),
 measured_at timestamptz,
 error text,
 alerted_step smallint NOT NULL DEFAULT 0,
 alerted_at timestamptz,
 updated_at timestamptz NOT NULL
);
"""

# irreversible: the rows are remeasured by the next tick and may be discarded.
DOWNGRADE_SQL = "DROP TABLE platform_quota_state;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
