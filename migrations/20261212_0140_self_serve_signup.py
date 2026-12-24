"""Create pending signups, their rate windows and a signup-scoped outbox (E18-S02).

Revision ID: 20261212_0140
Revises: 20261212_0139
"""

from __future__ import annotations

from typing import Protocol

revision = "20261212_0140"
down_revision = "20261212_0139"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
CREATE TABLE signup_request (
    id uuid PRIMARY KEY,
    email text NOT NULL,
    full_name text NOT NULL,
    company text NOT NULL,
    password_hash text,
    token_hash char(64) NOT NULL UNIQUE CHECK (token_hash ~ '^[0-9a-f]{64}$'),
    terms_version text NOT NULL,
    accepted_at timestamptz NOT NULL,
    created_at timestamptz NOT NULL,
    last_sent_at timestamptz NOT NULL,
    expires_at timestamptz NOT NULL CHECK (expires_at > created_at),
    verified_at timestamptz,
    superseded_at timestamptz,
    CHECK ((verified_at IS NULL AND superseded_at IS NULL) = (password_hash IS NOT NULL))
);
CREATE UNIQUE INDEX signup_request_live_email_idx ON signup_request (email)
    WHERE verified_at IS NULL AND superseded_at IS NULL;

CREATE TABLE signup_rate_limit (
    id bigserial PRIMARY KEY,
    dimension text NOT NULL
        CHECK (dimension IN ('ip', 'domain', 'email', 'resend_ip', 'verify_ip')),
    key_hash char(64) NOT NULL CHECK (key_hash ~ '^[0-9a-f]{64}$'),
    occurred_at timestamptz NOT NULL
);
CREATE INDEX signup_rate_window_idx
    ON signup_rate_limit (dimension, key_hash, occurred_at DESC);
CREATE INDEX signup_rate_cleanup_idx ON signup_rate_limit (occurred_at);

ALTER TABLE outbox ADD COLUMN signup_id uuid REFERENCES signup_request(id) ON DELETE CASCADE;
ALTER TABLE outbox
    DROP CONSTRAINT outbox_scope_valid,
    DROP CONSTRAINT outbox_identity_expiry_valid,
    ADD CONSTRAINT outbox_scope_valid
        CHECK (num_nonnulls(org_id, identity_id, signup_id) = 1),
    ADD CONSTRAINT outbox_identity_expiry_valid
        CHECK ((num_nonnulls(identity_id, signup_id) = 1) = (expires_at IS NOT NULL)),
    ADD CONSTRAINT outbox_signup_idempotency_unique UNIQUE (signup_id, idempotency_key);
CREATE INDEX outbox_signup_pending_idx
    ON outbox (signup_id, run_after, id)
    WHERE signup_id IS NOT NULL AND state IN ('pending', 'failed');
-- Without a SELECT policy a scoped RETURNING fails and a scoped DELETE matches nothing.
CREATE POLICY outbox_identity_select ON outbox FOR SELECT
    USING (
        org_id IS NULL
        AND identity_id = NULLIF(current_setting('app.identity_id', true), '')::uuid
    );
CREATE POLICY outbox_signup_select ON outbox FOR SELECT
    USING (
        org_id IS NULL
        AND signup_id = NULLIF(current_setting('app.signup_id', true), '')::uuid
    );
CREATE POLICY outbox_signup_insert ON outbox FOR INSERT
    WITH CHECK (
        org_id IS NULL
        AND signup_id = NULLIF(current_setting('app.signup_id', true), '')::uuid
    );
CREATE POLICY outbox_signup_delete ON outbox FOR DELETE
    USING (
        org_id IS NULL
        AND signup_id = NULLIF(current_setting('app.signup_id', true), '')::uuid
    );
"""

DOWNGRADE_SQL = """
DROP POLICY outbox_signup_delete ON outbox;
DROP POLICY outbox_signup_insert ON outbox;
DROP POLICY outbox_signup_select ON outbox;
DROP POLICY outbox_identity_select ON outbox;
DELETE FROM outbox WHERE signup_id IS NOT NULL;
DROP INDEX outbox_signup_pending_idx;
ALTER TABLE outbox
    DROP CONSTRAINT outbox_signup_idempotency_unique,
    DROP CONSTRAINT outbox_identity_expiry_valid,
    DROP CONSTRAINT outbox_scope_valid,
    DROP COLUMN signup_id,
    ADD CONSTRAINT outbox_scope_valid
        CHECK (num_nonnulls(org_id, identity_id) = 1),
    ADD CONSTRAINT outbox_identity_expiry_valid
        CHECK (
            (identity_id IS NULL AND expires_at IS NULL)
            OR (identity_id IS NOT NULL AND expires_at IS NOT NULL)
        );
DROP TABLE signup_rate_limit;
DROP TABLE signup_request;
"""


def upgrade(connection: MigrationConnection) -> None:
    """Add pre-tenant signup state; a signup row has neither an org nor an identity."""

    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    """Remove signup state; tenant and identity outbox rows are untouched."""

    connection.execute(DOWNGRADE_SQL)
