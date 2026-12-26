"""AI assistant connections and the organization's switch for them (E30-S14 P1, P6).

Revision ID: 20261226_0159
Revises: 20261226_0158

Downgrade drops every connection and the switch; assistants have to connect again.
"""

from __future__ import annotations

from flo.kernel.migrate import MigrationConnection

revision = "20261226_0159"
down_revision = "20261226_0158"

# Both tables are pre-tenant, like auth_session: the token is what names the tenant. No RLS.
UPGRADE_SQL = """
ALTER TABLE organization_code ADD COLUMN ai_assistants boolean NOT NULL DEFAULT false;
CREATE TABLE assistant_connection (
 id uuid PRIMARY KEY,
 org_id uuid NOT NULL REFERENCES organization(id) ON DELETE CASCADE,
 identity_id uuid NOT NULL REFERENCES identity(id) ON DELETE CASCADE,
 client_id text NOT NULL,
 client_name text NOT NULL,
 created_at timestamptz NOT NULL,
 connected_at timestamptz,
 last_used_at timestamptz
);
CREATE INDEX assistant_connection_person ON assistant_connection (identity_id, org_id);
CREATE INDEX assistant_connection_org ON assistant_connection (org_id);
CREATE TABLE assistant_token (
 token_hash text PRIMARY KEY,
 connection_id uuid NOT NULL REFERENCES assistant_connection(id) ON DELETE CASCADE,
 kind text NOT NULL CHECK (kind IN ('code', 'access', 'refresh')),
 created_at timestamptz NOT NULL,
 expires_at timestamptz NOT NULL,
 used_at timestamptz,
 code_challenge text,
 redirect_uri text
);
CREATE INDEX assistant_token_connection ON assistant_token (connection_id);
CREATE INDEX assistant_token_age ON assistant_token (created_at);
"""

DOWNGRADE_SQL = """
DROP TABLE assistant_token;
DROP TABLE assistant_connection;
ALTER TABLE organization_code DROP COLUMN ai_assistants;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
