"""Who changed a document since its last approval (E30-S17).

Revision ID: 20261225_0155
Revises: 20261225_0154

Only the table: earlier editors and submitters of documents already in progress are not known
reliably, and a document's creator needs no row.
"""

from __future__ import annotations

from typing import Protocol

revision = "20261225_0155"
down_revision = "20261225_0154"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
CREATE TABLE approval_contributor (
    org_id uuid NOT NULL REFERENCES organization(id),
    document_kind text NOT NULL,
    document_id uuid NOT NULL,
    user_id uuid NOT NULL REFERENCES identity(id),
    -- The running approval in which this person corrected a code while approving; NULL for an edit.
    corrected_in uuid,
    created_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (org_id, document_kind, document_id, user_id)
);
ALTER TABLE approval_contributor ENABLE ROW LEVEL SECURITY;
ALTER TABLE approval_contributor FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON approval_contributor
    USING (org_id = current_setting('app.org_id')::uuid)
    WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

DOWNGRADE_SQL = "DROP TABLE approval_contributor;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
