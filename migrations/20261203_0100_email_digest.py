"""Email priority for the daily cap, and notification rows waiting for the digest (E17-S03)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0100"
down_revision = "20261202_0098"

# Separate so tests that build only the outbox tables can apply this half.
OUTBOX_UPGRADE_SQL = """
ALTER TABLE outbox ADD COLUMN priority smallint NOT NULL DEFAULT 0 CHECK (priority IN (0, 1));
CREATE INDEX outbox_email_sent ON outbox (sent_at) WHERE topic = 'email' AND sent_at IS NOT NULL;
"""

NOTIFICATION_UPGRADE_SQL = """
ALTER TABLE notification ADD COLUMN email_pending boolean NOT NULL DEFAULT false;
ALTER TABLE notification ADD COLUMN digested_at timestamptz;
CREATE INDEX notification_email_pending ON notification (org_id, recipient_id) WHERE email_pending;
"""

# irreversible: which rows were still waiting for a digest, and when others were digested, is lost.
DOWNGRADE_SQL = """
DROP INDEX notification_email_pending;
ALTER TABLE notification DROP COLUMN email_pending;
ALTER TABLE notification DROP COLUMN digested_at;
DROP INDEX outbox_email_sent;
ALTER TABLE outbox DROP COLUMN priority;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(OUTBOX_UPGRADE_SQL + NOTIFICATION_UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
