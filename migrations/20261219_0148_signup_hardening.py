"""Move signup tokens to their own table and drop the signup password (E18-S10).

Revision ID: 20261219_0148
Revises: 20261219_0147

Downgrade loses pending signups: the previous schema requires a password hash on every live
request, and none exists, so they are deleted (their outbox rows cascade). Verified and
superseded requests, tenants and identities are kept.
"""

from __future__ import annotations

from typing import Protocol

revision = "20261219_0148"
down_revision = "20261219_0147"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


# signup_token has the posture of signup_request (0140): a pre-tenant table with no org_id, no
# RLS, no policies and no extra grants, reached only by SignupService on the auth connection.
UPGRADE_SQL = """
CREATE TABLE signup_token (
    token_hash char(64) PRIMARY KEY CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    request_id uuid NOT NULL REFERENCES signup_request(id) ON DELETE CASCADE,
    created_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL
);
CREATE INDEX signup_token_request_idx ON signup_token (request_id);
INSERT INTO signup_token SELECT token_hash, id, created_at, expires_at FROM signup_request;
ALTER TABLE signup_request DROP COLUMN token_hash;
DO $$
DECLARE name text;
BEGIN
    SELECT conname INTO STRICT name FROM pg_constraint
     WHERE conrelid = 'signup_request'::regclass AND contype = 'c'
       AND strpos(pg_get_constraintdef(oid), 'password_hash') > 0;
    EXECUTE format('ALTER TABLE signup_request DROP CONSTRAINT %I', name);
END $$;
ALTER TABLE signup_request DROP COLUMN password_hash;
ALTER TABLE signup_request ALTER COLUMN accepted_at DROP NOT NULL;
UPDATE signup_request SET accepted_at = NULL
 WHERE verified_at IS NULL AND superseded_at IS NULL;
"""

DOWNGRADE_SQL = """
DELETE FROM signup_request WHERE verified_at IS NULL AND superseded_at IS NULL;
ALTER TABLE signup_request
    ADD COLUMN token_hash char(64),
    ADD COLUMN password_hash text;
UPDATE signup_request r SET token_hash = (
    SELECT t.token_hash FROM signup_token t WHERE t.request_id = r.id
     ORDER BY t.created_at DESC, t.token_hash LIMIT 1
);
UPDATE signup_request SET accepted_at = created_at WHERE accepted_at IS NULL;
ALTER TABLE signup_request
    ALTER COLUMN token_hash SET NOT NULL,
    ALTER COLUMN accepted_at SET NOT NULL,
    ADD UNIQUE (token_hash),
    ADD CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    ADD CHECK ((verified_at IS NULL AND superseded_at IS NULL) = (password_hash IS NOT NULL));
DROP TABLE signup_token;
"""


def upgrade(connection: MigrationConnection) -> None:
    """Keep every pending link working; forget every typed-at-signup password."""

    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    """Restore the 0140 shape; pending signups are lost (see the module docstring)."""

    connection.execute(DOWNGRADE_SQL)
