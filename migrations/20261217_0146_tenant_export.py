"""Unattended full export of a tenant's data and attachments (E18-S07, TEN-008, COMP-005).

Revision ID: 20261217_0146
Revises: 20261215_0145
"""

from flo.kernel.migrate import MigrationConnection

revision = "20261217_0146"
down_revision = "20261215_0145"

UPGRADE_SQL = """
CREATE TABLE tenant_export (
 org_id uuid NOT NULL REFERENCES organization(id),
 id uuid NOT NULL,
 requester_id uuid NOT NULL REFERENCES identity(id),
 status text NOT NULL DEFAULT 'queued'
  CHECK (status IN ('queued','running','done','failed','expired')),
 plan jsonb,
 manifest jsonb,
 error text,
 created_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz,
 expires_at timestamptz,
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (org_id, id)
);
CREATE UNIQUE INDEX tenant_export_one_open ON tenant_export (org_id)
 WHERE status IN ('queued','running');
CREATE INDEX tenant_export_expiry ON tenant_export (expires_at) WHERE status = 'done';
CREATE TABLE tenant_export_part (
 org_id uuid NOT NULL,
 export_id uuid NOT NULL,
 n integer NOT NULL CHECK (n >= 1),
 file_name text NOT NULL,
 storage_key text,
 size_bytes bigint NOT NULL,
 sha256 char(64) NOT NULL,
 PRIMARY KEY (org_id, export_id, n),
 FOREIGN KEY (org_id, export_id) REFERENCES tenant_export (org_id, id) ON DELETE CASCADE
);
ALTER TABLE tenant_export ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_export FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenant_export
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
ALTER TABLE tenant_export_part ENABLE ROW LEVEL SECURITY;
ALTER TABLE tenant_export_part FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON tenant_export_part
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: drops the export history; stored files are left to the bucket.
DOWNGRADE_SQL = """
DROP TABLE tenant_export_part;
DROP TABLE tenant_export;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
