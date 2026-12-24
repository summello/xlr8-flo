"""Daily activity rows for MAU metering (E18-S03, TEN-003)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261211_0137"
down_revision = "20261209_0135"

# No RLS: written by the session store before any tenant scope exists; three ids and a date.
UPGRADE_SQL = """
CREATE TABLE mau_day (
 org_id uuid NOT NULL REFERENCES organization(id) ON DELETE RESTRICT,
 identity_id uuid NOT NULL REFERENCES identity(id) ON DELETE RESTRICT,
 day date NOT NULL,
 PRIMARY KEY (org_id, identity_id, day)
);
CREATE INDEX mau_day_day ON mau_day (day);
INSERT INTO mau_day (org_id, identity_id, day)
 SELECT org_id, identity_id, (last_seen_at AT TIME ZONE 'UTC')::date
   FROM auth_session
  WHERE org_id IS NOT NULL AND mfa_verified_at IS NOT NULL
    AND last_seen_at >= now() - interval '35 days'
 ON CONFLICT DO NOTHING;
"""

# irreversible: the rows are derived from activity and may be discarded.
DOWNGRADE_SQL = "DROP TABLE mau_day;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
