"""In-app feedback: route, correlation id and message, per tenant (E20-S03, SUP-002)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261209_0135"
down_revision = "20261209_0134"

UPGRADE_SQL = """
CREATE TABLE feedback (
 id uuid PRIMARY KEY,
 org_id uuid NOT NULL REFERENCES organization(id),
 identity_id uuid NOT NULL REFERENCES identity(id),
 route text NOT NULL CHECK (length(route) BETWEEN 1 AND 512 AND route LIKE '/%'),
 correlation_id text CHECK (correlation_id ~ '^[A-Za-z0-9-]{1,64}$'),
 message text NOT NULL CHECK (length(message) BETWEEN 1 AND 2000),
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX feedback_person ON feedback (org_id, identity_id, created_at);
ALTER TABLE feedback ENABLE ROW LEVEL SECURITY;
ALTER TABLE feedback FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON feedback
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: drops every stored feedback row.
DOWNGRADE_SQL = "DROP TABLE feedback;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
