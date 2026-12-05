"""Per-person locale, time zone and theme on identity; per-user grid preferences (E17-S06)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0101"
down_revision = "20261203_0100"

UPGRADE_SQL = """
ALTER TABLE identity
 ADD COLUMN locale text,
 ADD COLUMN time_zone text,
 ADD COLUMN theme text NOT NULL DEFAULT 'system',
 ADD CONSTRAINT identity_theme_valid CHECK (theme IN ('light','dark','system'));
CREATE TABLE user_grid_preference (
 org_id uuid NOT NULL REFERENCES organization(id),
 user_id uuid NOT NULL REFERENCES identity(id),
 grid_id text NOT NULL CHECK (grid_id ~ '^[a-z0-9][a-z0-9._-]{0,63}$'),
 preferences jsonb NOT NULL CHECK (octet_length(preferences::text) <= 65536),
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (org_id, user_id, grid_id)
);
ALTER TABLE user_grid_preference ENABLE ROW LEVEL SECURITY;
ALTER TABLE user_grid_preference FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON user_grid_preference
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: preference data is dropped by design (the 0072 display-name precedent).
DOWNGRADE_SQL = """
DROP TABLE user_grid_preference;
ALTER TABLE identity
 DROP CONSTRAINT identity_theme_valid,
 DROP COLUMN theme,
 DROP COLUMN time_zone,
 DROP COLUMN locale;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
