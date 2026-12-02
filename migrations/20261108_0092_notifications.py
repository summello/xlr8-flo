"""Notification engine: one row per notified member and event, plus per-event preferences (E17-S02)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261108_0092"
down_revision = "20261108_0091"

UPGRADE_SQL = """
CREATE TABLE notification (
 org_id uuid NOT NULL REFERENCES organization(id),
 id uuid PRIMARY KEY,
 recipient_id uuid NOT NULL REFERENCES identity(id),
 event text NOT NULL,
 reference text,
 link text NOT NULL CHECK (link LIKE '/%' AND link NOT LIKE '//%'),
 idempotency_key text NOT NULL CHECK (idempotency_key <> ''),
 in_app boolean NOT NULL,
 email boolean NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 read_at timestamptz,
 UNIQUE (org_id, recipient_id, idempotency_key)
);
CREATE INDEX notification_inbox ON notification (org_id, recipient_id, created_at DESC, id DESC)
 WHERE in_app;
ALTER TABLE notification ENABLE ROW LEVEL SECURITY;
ALTER TABLE notification FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON notification
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);

CREATE TABLE notification_preference (
 org_id uuid NOT NULL REFERENCES organization(id),
 user_id uuid NOT NULL REFERENCES identity(id),
 event text NOT NULL,
 in_app boolean NOT NULL,
 email boolean NOT NULL,
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (org_id, user_id, event)
);
ALTER TABLE notification_preference ENABLE ROW LEVEL SECURITY;
ALTER TABLE notification_preference FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON notification_preference
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: dropping these tables loses every stored notification and preference.
DOWNGRADE_SQL = """
DROP TABLE notification_preference;
DROP TABLE notification;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
