"""What a withdrawn tenant's deletion needs, kept when its code row goes (E30-S04).

Revision ID: 20261219_0149
Revises: 20261219_0148
"""

from flo.kernel.migrate import MigrationConnection

revision = "20261219_0149"
down_revision = "20261219_0148"

# A global operator table like `tenant_deletion`: no route reads it. No backfill: row security
# hides earlier withdrawals from a migration; `deletion adopt` writes those one at a time.
UPGRADE_SQL = """
CREATE TABLE tenant_withdrawal (
 org_id uuid PRIMARY KEY REFERENCES organization(id),
 code text NOT NULL,
 withdrawn_at timestamptz NOT NULL,
 retention_years integer NOT NULL CHECK (retention_years BETWEEN 1 AND 30),
 legal_hold_reason text,
 identity_ids uuid[] NOT NULL
);
"""

# irreversible: the legal holds, retention years and member lists of withdrawn tenants are lost.
DOWNGRADE_SQL = """
DROP TABLE tenant_withdrawal;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
