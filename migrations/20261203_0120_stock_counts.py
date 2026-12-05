"""Stock counts: the request and decision behind each adjustment movement (E14-S07, D-37)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0120"
down_revision = "20261203_0119"

UPGRADE_SQL = """
CREATE TABLE stock_count (
 id uuid PRIMARY KEY, org_id uuid NOT NULL REFERENCES organization(id),
 warehouse_id uuid NOT NULL, item_id uuid NOT NULL, location_id uuid,
 counted_quantity NUMERIC(18,4) NOT NULL CHECK (counted_quantity >= 0),
 on_hand_at_count NUMERIC(18,4) NOT NULL,
 delta NUMERIC(18,4) NOT NULL CHECK (delta <> 0),
 estimated_value NUMERIC(18,4) NOT NULL, currency char(3) NOT NULL,
 unit_cost NUMERIC(18,4) CHECK (unit_cost >= 0),
 reason text NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 500),
 reference text CHECK (char_length(reference) BETWEEN 1 AND 200),
 status text NOT NULL CHECK (status IN ('pending','posted','rejected')),
 requires_approval boolean NOT NULL, threshold NUMERIC(18,4),
 requested_by uuid NOT NULL REFERENCES identity(id),
 requested_at timestamptz NOT NULL DEFAULT now(),
 decided_by uuid REFERENCES identity(id), decided_at timestamptz,
 decision_note text CHECK (char_length(decision_note) BETWEEN 1 AND 500),
 movement_id uuid,
 UNIQUE (org_id, id),
 FOREIGN KEY (org_id, warehouse_id) REFERENCES warehouse(org_id, id),
 FOREIGN KEY (org_id, item_id) REFERENCES catalogue_item(org_id, id),
 FOREIGN KEY (org_id, location_id) REFERENCES warehouse_location(org_id, id),
 FOREIGN KEY (org_id, movement_id) REFERENCES stock_movement(org_id, id),
 CONSTRAINT stock_count_gain_cost CHECK ((delta > 0) = (unit_cost IS NOT NULL)),
 CONSTRAINT stock_count_posted_movement CHECK ((status = 'posted') = (movement_id IS NOT NULL)),
 CONSTRAINT stock_count_decided CHECK (status = 'pending' OR decided_at IS NOT NULL)
);
CREATE INDEX stock_count_warehouse ON stock_count(org_id, warehouse_id, requested_at, id);
ALTER TABLE stock_count ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_count FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stock_count
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

DOWNGRADE_SQL = "DROP TABLE stock_count;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    # irreversible: down drops the count requests and decisions; movements and audit rows keep them.
    connection.execute(DOWNGRADE_SQL)
