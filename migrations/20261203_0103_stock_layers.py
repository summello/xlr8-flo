"""FIFO stock layers, movement lineage and assignments (E14-S03)."""

from typing import Protocol

revision = "20261203_0103"
down_revision = "20261203_0102"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


# No back-fill: M4 is unreleased, so no real movement predates layers. stock_movement is FORCE RLS,
# so each organization is read under its own scope.
GUARD_SQL = """
DO $$
DECLARE o uuid;
BEGIN
 FOR o IN SELECT id FROM organization LOOP
  PERFORM set_config('app.org_id', o::text, true);
  IF EXISTS (SELECT 1 FROM stock_movement) THEN
   RAISE EXCEPTION 'stock_movement has rows: purge pre-release test data before E14-S03';
  END IF;
 END LOOP;
END $$;
"""

UPGRADE_SQL = """
CREATE TABLE stock_layer (
 id uuid PRIMARY KEY, org_id uuid NOT NULL REFERENCES organization(id),
 warehouse_id uuid NOT NULL, item_id uuid NOT NULL, origin_receipt_id uuid NOT NULL,
 received_at timestamptz NOT NULL,
 quantity_remaining NUMERIC(18,4) NOT NULL CHECK (quantity_remaining >= 0),
 UNIQUE (org_id, id),
 FOREIGN KEY (org_id, warehouse_id) REFERENCES warehouse(org_id, id),
 FOREIGN KEY (org_id, item_id) REFERENCES catalogue_item(org_id, id),
 FOREIGN KEY (org_id, origin_receipt_id) REFERENCES stock_movement(org_id, id)
);
CREATE INDEX stock_layer_fifo ON stock_layer(org_id, warehouse_id, item_id, received_at, id)
 WHERE quantity_remaining > 0;
ALTER TABLE stock_layer ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_layer FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stock_layer
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TABLE stock_movement_layer (
 org_id uuid NOT NULL REFERENCES organization(id),
 movement_id uuid NOT NULL, origin_receipt_id uuid NOT NULL,
 quantity NUMERIC(18,4) NOT NULL CHECK (quantity > 0),
 PRIMARY KEY (org_id, movement_id, origin_receipt_id),
 FOREIGN KEY (org_id, movement_id) REFERENCES stock_movement(org_id, id),
 FOREIGN KEY (org_id, origin_receipt_id) REFERENCES stock_movement(org_id, id)
);
CREATE TRIGGER stock_movement_layer_append_only BEFORE UPDATE OR DELETE ON stock_movement_layer
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
CREATE TRIGGER stock_movement_layer_append_only_truncate BEFORE TRUNCATE ON stock_movement_layer
 FOR EACH STATEMENT EXECUTE FUNCTION raise_append_only();
ALTER TABLE stock_movement_layer ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_movement_layer FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stock_movement_layer
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TABLE stock_assignment (
 org_id uuid NOT NULL REFERENCES organization(id),
 movement_id uuid NOT NULL, project_id uuid,
 custodian_id uuid REFERENCES identity(id),
 location_note text CHECK (char_length(location_note) BETWEEN 1 AND 200),
 PRIMARY KEY (org_id, movement_id),
 FOREIGN KEY (org_id, movement_id) REFERENCES stock_movement(org_id, id),
 FOREIGN KEY (org_id, project_id) REFERENCES project(org_id, id),
 CONSTRAINT stock_assignment_target
  CHECK (project_id IS NOT NULL OR custodian_id IS NOT NULL OR location_note IS NOT NULL)
);
CREATE TRIGGER stock_assignment_append_only BEFORE UPDATE OR DELETE ON stock_assignment
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
CREATE TRIGGER stock_assignment_append_only_truncate BEFORE TRUNCATE ON stock_assignment
 FOR EACH STATEMENT EXECUTE FUNCTION raise_append_only();
ALTER TABLE stock_assignment ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_assignment FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stock_assignment
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE INDEX stock_movement_returns ON stock_movement(org_id, source_id) WHERE kind = 'return';
"""

DOWNGRADE_SQL = """
DROP INDEX stock_movement_returns;
DROP TABLE stock_assignment;
DROP TABLE stock_movement_layer;
DROP TABLE stock_layer;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(GUARD_SQL + UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    # irreversible: layers, lineage and assignment targets have no earlier home; down drops them.
    connection.execute(DOWNGRADE_SQL)
