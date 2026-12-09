"""Who follows which document, for note notices (E17-S05, COL-009)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0127"
down_revision = "20261203_0126"

UPGRADE_SQL = """
CREATE TABLE document_subscription (
 org_id uuid NOT NULL REFERENCES organization(id),
 user_id uuid NOT NULL REFERENCES identity(id),
 document_type text NOT NULL CHECK (document_type <> ''),
 document_id uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (org_id, document_type, document_id, user_id)
);
ALTER TABLE document_subscription ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_subscription FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON document_subscription
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: dropping the table loses every subscription.
DOWNGRADE_SQL = """
DROP TABLE document_subscription;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
