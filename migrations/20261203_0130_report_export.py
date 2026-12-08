"""Background report exports (E15-S09, RPT-011, IMP-012)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0130"
down_revision = "20261203_0127"

UPGRADE_SQL = """
CREATE TABLE report_export (
 org_id uuid NOT NULL REFERENCES organization(id),
 id uuid NOT NULL,
 requester_id uuid NOT NULL REFERENCES identity(id),
 job_id uuid,
 target_kind text NOT NULL CHECK (target_kind IN ('organization','unit','project')),
 target_id uuid,
 format text NOT NULL CHECK (format IN ('html','pdf','xlsx')),
 request jsonb NOT NULL,
 status text NOT NULL DEFAULT 'queued'
  CHECK (status IN ('queued','running','done','failed','cancelled','expired')),
 cancel_requested boolean NOT NULL DEFAULT false,
 progress jsonb,
 storage_key text,
 file_name text,
 size_bytes integer,
 rows integer,
 error text,
 created_at timestamptz NOT NULL DEFAULT now(),
 finished_at timestamptz,
 expires_at timestamptz,
 PRIMARY KEY (org_id, id),
 CONSTRAINT report_export_target CHECK ((target_kind = 'organization') = (target_id IS NULL)),
 CONSTRAINT report_export_file CHECK ((status = 'done') = (storage_key IS NOT NULL))
);
CREATE INDEX report_export_requester ON report_export (org_id, requester_id, created_at DESC);
CREATE INDEX report_export_expiry ON report_export (expires_at) WHERE status = 'done';
ALTER TABLE report_export ENABLE ROW LEVEL SECURITY;
ALTER TABLE report_export FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON report_export
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: drops the export history; stored files are left to the bucket.
DOWNGRADE_SQL = "DROP TABLE report_export;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
