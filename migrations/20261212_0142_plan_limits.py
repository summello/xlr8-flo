"""Plan limits per tenant (E18-S04, TEN-004, D-68).

Revision ID: 20261212_0142
Revises: 20261212_0141
"""

from flo.kernel.migrate import MigrationConnection

revision = "20261212_0142"
down_revision = "20261212_0141"

# `plan` is global like organization_code: no org_id, no RLS. Overrides are NULL until an
# operator raises a tenant; effective limit = COALESCE(override, plan value).
UPGRADE_SQL = """
CREATE TABLE plan (
 code text PRIMARY KEY,
 max_users int NOT NULL CHECK (max_users > 0),
 max_projects int NOT NULL CHECK (max_projects > 0),
 max_storage_bytes bigint NOT NULL CHECK (max_storage_bytes > 0),
 max_monthly_emails int NOT NULL CHECK (max_monthly_emails > 0)
);
INSERT INTO plan VALUES ('free', 25, 500, 1000000000, 300);
ALTER TABLE organization_code
 ADD COLUMN plan_code text NOT NULL DEFAULT 'free' REFERENCES plan(code),
 ADD COLUMN max_users int CHECK (max_users IS NULL OR max_users > 0),
 ADD COLUMN max_projects int CHECK (max_projects IS NULL OR max_projects > 0),
 ADD COLUMN max_storage_bytes bigint CHECK (max_storage_bytes IS NULL OR max_storage_bytes > 0),
 ADD COLUMN max_monthly_emails int CHECK (max_monthly_emails IS NULL OR max_monthly_emails > 0);
"""

# irreversible: operator-raised per-tenant limits are discarded.
DOWNGRADE_SQL = """
ALTER TABLE organization_code DROP COLUMN plan_code, DROP COLUMN max_users,
 DROP COLUMN max_projects, DROP COLUMN max_storage_bytes, DROP COLUMN max_monthly_emails;
DROP TABLE plan;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
