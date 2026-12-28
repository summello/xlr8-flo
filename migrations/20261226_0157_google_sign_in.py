"""An external identity beside the password (E30-S08 P2).

Revision ID: 20261226_0157
Revises: 20261226_0156

Downgrade refuses while any identity has no password; it then drops every Google link and every
sign-in attempt in flight.
"""

from __future__ import annotations

from flo.kernel.migrate import MigrationConnection

revision = "20261226_0157"
down_revision = "20261226_0156"

# Pre-tenant tables, like signup_request: no org_id, no RLS, no extra grants.
UPGRADE_SQL = """
CREATE TABLE identity_external (
 id uuid PRIMARY KEY,
 identity_id uuid NOT NULL REFERENCES identity(id) ON DELETE RESTRICT,
 provider text NOT NULL CHECK (provider IN ('google')),
 subject text NOT NULL,
 created_at timestamptz NOT NULL DEFAULT now(),
 last_used_at timestamptz,
 UNIQUE (provider, subject),
 UNIQUE (identity_id, provider)
);
ALTER TABLE identity ALTER COLUMN password_hash DROP NOT NULL;
CREATE TABLE oidc_login (
 state_hash text PRIMARY KEY,
 browser_hash text NOT NULL,
 nonce text NOT NULL,
 code_verifier text NOT NULL,
 purpose text NOT NULL CHECK (purpose IN ('sign_in', 'trial', 'link')),
 identity_id uuid REFERENCES identity(id) ON DELETE CASCADE,
 expires_at timestamptz NOT NULL,
 used_at timestamptz
);
CREATE INDEX oidc_login_expiry ON oidc_login (expires_at);
"""

DOWNGRADE_SQL = """
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM identity WHERE password_hash IS NULL) THEN
  RAISE EXCEPTION 'cannot downgrade: an identity has no password';
 END IF;
END $$;
ALTER TABLE identity ALTER COLUMN password_hash SET NOT NULL;
DROP TABLE oidc_login;
DROP TABLE identity_external;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
