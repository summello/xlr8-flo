"""Rebuildable daily ledger summary and its refresh state (E15-S02, ARCH-004, RPT-014)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0102"
down_revision = "20261203_0101"

# Derived data: no FK to project, so a summary row never blocks a project change. No FK to
# organization either: inserting rows would hold FOR KEY SHARE on it for the whole refresh and
# block `allocate`, which locks the organization row FOR UPDATE. RLS still confines org_id.
UPGRADE_SQL = """
CREATE TABLE reporting_ledger_day (
 org_id uuid NOT NULL,
 project_id uuid NOT NULL,
 unit_id uuid NOT NULL,
 abandoned boolean NOT NULL,
 currency char(3) NOT NULL,
 bucket ledger_bucket NOT NULL,
 effective_date date NOT NULL,
 amount numeric(18,4) NOT NULL,
 entries integer NOT NULL CHECK (entries > 0),
 PRIMARY KEY (org_id, project_id, currency, bucket, effective_date)
);
CREATE INDEX reporting_ledger_day_range ON reporting_ledger_day (org_id, effective_date);
ALTER TABLE reporting_ledger_day ENABLE ROW LEVEL SECURITY;
ALTER TABLE reporting_ledger_day FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON reporting_ledger_day
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);

CREATE TABLE reporting_summary_state (
 org_id uuid NOT NULL REFERENCES organization(id),
 summary text NOT NULL CHECK (summary IN ('ledger_day')),
 as_of timestamptz,
 ledger_entries bigint,
 project_key text,
 refreshed_at timestamptz,
 last_attempt_at timestamptz,
 last_attempt text CHECK (last_attempt IN ('ok','failed')),
 last_error_class text,
 PRIMARY KEY (org_id, summary)
);
ALTER TABLE reporting_summary_state ENABLE ROW LEVEL SECURITY;
ALTER TABLE reporting_summary_state FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON reporting_summary_state
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# Both tables are derived from the ledger: the next refresh rebuilds them.
DOWNGRADE_SQL = """
DROP TABLE reporting_ledger_day;
DROP TABLE reporting_summary_state;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
