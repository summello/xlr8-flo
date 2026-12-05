"""A unit grant covers every unit beneath it: unit scopes hang under their parent unit (D-24)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0113"
down_revision = "20261203_0112"

# Data is derived from org_unit, so down then up is lossless. Per-org set_config keeps the
# back-fill working under forced RLS when the migrator cannot bypass it.
UPGRADE_SQL = """
ALTER TABLE authorization_scope DROP CONSTRAINT authorization_scope_bu_parent_valid;
ALTER TABLE authorization_scope ADD CONSTRAINT authorization_scope_bu_parent_valid
 CHECK (scope_type <> 'bu' OR parent_scope_type IN ('org', 'bu'));
DO $migration$
DECLARE org uuid;
BEGIN
 FOR org IN SELECT id FROM organization LOOP
  PERFORM set_config('app.org_id', org::text, true);
  UPDATE authorization_scope s
     SET parent_scope_type = 'bu', parent_scope_id = u.parent_id
    FROM org_unit u
   WHERE s.org_id = org AND s.org_id = u.org_id AND s.scope_type = 'bu'
     AND s.scope_id = u.id AND u.parent_id IS NOT NULL;
 END LOOP;
END
$migration$;
"""

DOWNGRADE_SQL = """
DO $migration$
DECLARE org uuid;
BEGIN
 FOR org IN SELECT id FROM organization LOOP
  PERFORM set_config('app.org_id', org::text, true);
  UPDATE authorization_scope SET parent_scope_type = 'org', parent_scope_id = org
   WHERE org_id = org AND scope_type = 'bu';
 END LOOP;
END
$migration$;
ALTER TABLE authorization_scope DROP CONSTRAINT authorization_scope_bu_parent_valid;
ALTER TABLE authorization_scope ADD CONSTRAINT authorization_scope_bu_parent_valid
 CHECK (scope_type <> 'bu' OR parent_scope_type = 'org');
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
