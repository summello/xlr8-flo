"""Uploads in flight, and the count of removed sign-up mail (E30-S13 P1, P12).

Revision ID: 20261225_0154
Revises: 20261225_0153

Downgrade forgets both tables: an upload cut off in the last day may leave its object in the
bucket, and this month's email total reads low by the removed messages. No other row changes.
"""

from __future__ import annotations

from flo.kernel.migrate import MigrationConnection

revision = "20261225_0154"
down_revision = "20261225_0153"

# email_sent_removed has the posture of signup_token (0148): a platform table with no org_id, no
# RLS, no policies and no extra grants. It holds a month and a number, nothing about anyone.
UPGRADE_SQL = """
CREATE TABLE pending_object (
 storage_key uuid PRIMARY KEY,
 org_id uuid NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX pending_object_age ON pending_object (org_id, created_at);
ALTER TABLE pending_object ENABLE ROW LEVEL SECURITY;
ALTER TABLE pending_object FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON pending_object
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TABLE email_sent_removed (
 month date PRIMARY KEY CHECK (extract(day FROM month) = 1),
 sent integer NOT NULL CHECK (sent > 0)
);
"""

DOWNGRADE_SQL = """
DROP TABLE email_sent_removed;
DROP TABLE pending_object;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
