"""Governed shared dashboard views: retire-not-delete, one way (E15-S16, D-59)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0132"
down_revision = "20261203_0131"

UPGRADE_SQL = """
CREATE TABLE shared_view (
 id uuid PRIMARY KEY,
 org_id uuid NOT NULL REFERENCES organization(id),
 name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
 unit_id uuid,
 project_id uuid,
 grain text NOT NULL CHECK (grain IN ('year','quarter','fiscal_period','month','week')),
 period text NOT NULL CHECK (period IN ('mtd','qtd','ytd','fiscal_year','range')),
 from_date date,
 to_date date,
 status text NOT NULL DEFAULT 'published' CHECK (status IN ('published','retired')),
 created_at timestamptz NOT NULL DEFAULT now(),
 created_by uuid NOT NULL REFERENCES identity(id),
 retired_at timestamptz,
 retired_by uuid REFERENCES identity(id),
 version integer NOT NULL DEFAULT 1,
 UNIQUE (org_id, id),
 FOREIGN KEY (org_id, unit_id) REFERENCES org_unit(org_id, id),
 FOREIGN KEY (org_id, project_id) REFERENCES project(org_id, id),
 CONSTRAINT shared_view_one_target CHECK (unit_id IS NULL OR project_id IS NULL),
 CONSTRAINT shared_view_range CHECK (
   (period = 'range') = (from_date IS NOT NULL) AND (period = 'range') = (to_date IS NOT NULL)
   AND (from_date IS NULL OR from_date <= to_date)),
 CONSTRAINT shared_view_retired CHECK (
   (status = 'retired') = (retired_at IS NOT NULL) AND (retired_at IS NULL) = (retired_by IS NULL))
);
CREATE INDEX shared_view_published ON shared_view (org_id) WHERE status = 'published';
CREATE TRIGGER shared_view_no_delete BEFORE DELETE ON shared_view
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
CREATE FUNCTION shared_view_retired_is_final() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF OLD.status = 'retired' THEN
  RAISE EXCEPTION 'shared view % is retired and cannot change', OLD.id
   USING ERRCODE = 'check_violation';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER shared_view_one_way BEFORE UPDATE ON shared_view
 FOR EACH ROW EXECUTE FUNCTION shared_view_retired_is_final();
ALTER TABLE shared_view ENABLE ROW LEVEL SECURITY;
ALTER TABLE shared_view FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON shared_view
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: drops every shared view; raise_append_only() stays.
DOWNGRADE_SQL = """
DROP TRIGGER shared_view_one_way ON shared_view;
DROP TRIGGER shared_view_no_delete ON shared_view;
DROP TABLE shared_view;
DROP FUNCTION shared_view_retired_is_final();
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
