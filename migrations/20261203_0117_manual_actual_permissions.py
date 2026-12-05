"""D-36: the manual actual posting permission (E14-S10), granted to existing tenants."""

from typing import Protocol

revision = "20261203_0117"
down_revision = "20261203_0116"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


CODE = "budget.actual.post"
# D-36. The suffix is not read or view, so the auditor never gets it.
ROLES = ("budget-finance-user", "organization-administrator")
_ROLES = ",".join(f"'{role}'" for role in ROLES)

# Every grant this migration inserts is recorded so downgrade removes exactly those.
TRACK = "migration_0116_grant"

UPGRADE_SQL = f"""
CREATE TABLE {TRACK}(org_id uuid NOT NULL, role_id uuid NOT NULL);
ALTER TABLE {TRACK} ENABLE ROW LEVEL SECURITY;
ALTER TABLE {TRACK} FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON {TRACK}
 USING(org_id=current_setting('app.org_id')::uuid)
 WITH CHECK(org_id=current_setting('app.org_id')::uuid);

DO $$ DECLARE org uuid; added integer; BEGIN
 INSERT INTO permission(code) VALUES ('{CODE}') ON CONFLICT DO NOTHING;
 GET DIAGNOSTICS added = ROW_COUNT;
 -- the tracking table is tenant-scoped, so whether this migration inserted the permission
 -- itself is kept in its comment
 IF added > 0 THEN COMMENT ON TABLE {TRACK} IS 'permission_inserted'; END IF;
 FOR org IN SELECT DISTINCT org_id FROM role LOOP
  PERFORM set_config('app.org_id',org::text,true);
  WITH ins AS (INSERT INTO role_permission(org_id,role_id,permission_code)
   SELECT org,r.id,'{CODE}' FROM role r
   WHERE r.org_id=org AND r.is_system AND r.code IN ({_ROLES})
   ON CONFLICT DO NOTHING RETURNING org_id,role_id)
   INSERT INTO {TRACK}(org_id,role_id) SELECT org_id,role_id FROM ins;
 END LOOP;
END $$;
"""

DOWNGRADE_SQL = f"""
DO $$ DECLARE org uuid; inserted boolean;
BEGIN
 inserted := coalesce(obj_description('{TRACK}'::regclass, 'pg_class'), '') = 'permission_inserted';
 FOR org IN SELECT DISTINCT org_id FROM role LOOP
  PERFORM set_config('app.org_id',org::text,true);
  DELETE FROM role_permission rp USING {TRACK} t
   WHERE t.org_id=org AND rp.org_id=org AND rp.role_id=t.role_id AND rp.permission_code='{CODE}';
  -- a permission this migration created has no grants that predate it
  IF inserted THEN DELETE FROM role_permission WHERE permission_code='{CODE}'; END IF;
 END LOOP;
 IF inserted THEN DELETE FROM permission WHERE code='{CODE}'; END IF;
END $$;
DROP TABLE {TRACK};
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
