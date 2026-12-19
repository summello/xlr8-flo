"""Tenant deletion: legal hold, retention years, and the deletion tombstone (E18-S08).

Revision ID: 20261219_0147
Revises: 20261217_0146
"""

from flo.kernel.migrate import MigrationConnection

revision = "20261219_0147"
down_revision = "20261217_0146"

# `tenant_deletion` is a global operator table: no route reads it, and its org_id names a tenant
# whose code row is gone.
UPGRADE_SQL = """
ALTER TABLE organization_code
 ADD COLUMN legal_hold_reason text,
 ADD COLUMN retention_years integer NOT NULL DEFAULT 8
 CHECK (retention_years BETWEEN 1 AND 30);
CREATE TABLE tenant_deletion (
 org_id uuid PRIMARY KEY REFERENCES organization(id),
 code text NOT NULL,
 deleted_at timestamptz NOT NULL,
 retain_until timestamptz NOT NULL,
 certificate jsonb NOT NULL,
 certificate_sha256 text NOT NULL
);
CREATE INDEX tenant_deletion_code ON tenant_deletion (code, deleted_at DESC);
"""

# irreversible: the certificates and any legal hold are discarded. Deleted tenants stay deleted.
DOWNGRADE_SQL = """
DROP TABLE tenant_deletion;
ALTER TABLE organization_code
 DROP COLUMN retention_years,
 DROP COLUMN legal_hold_reason;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
