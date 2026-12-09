"""Append-only stock movements and the in-transaction stock balance (E14-S02)."""

from typing import Protocol

revision = "20261202_0094"
down_revision = "20261108_0093"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
CREATE TABLE stock_movement (
 id uuid PRIMARY KEY, org_id uuid NOT NULL REFERENCES organization(id),
 warehouse_id uuid NOT NULL, item_id uuid NOT NULL, location_id uuid,
 kind text NOT NULL CHECK (kind IN
  ('receipt','transfer_out','transfer_in','assignment','return','adjustment','disposal')),
 quantity NUMERIC(18,4) NOT NULL CHECK (quantity <> 0),
 unit_cost NUMERIC(18,4) CHECK (unit_cost >= 0), currency char(3),
 reason text NOT NULL CHECK (char_length(reason) BETWEEN 1 AND 500),
 source_type text NOT NULL CHECK (source_type IN ('manual','movement','po','count')),
 source_id uuid, reference text CHECK (char_length(reference) <= 200), transfer_id uuid,
 actor_id uuid NOT NULL REFERENCES identity(id),
 occurred_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (org_id, id),
 FOREIGN KEY (org_id, warehouse_id) REFERENCES warehouse(org_id, id),
 FOREIGN KEY (org_id, item_id) REFERENCES catalogue_item(org_id, id),
 FOREIGN KEY (org_id, location_id) REFERENCES warehouse_location(org_id, id),
 CONSTRAINT stock_movement_sign CHECK (
  (kind IN ('receipt','transfer_in','return') AND quantity > 0)
  OR (kind IN ('transfer_out','assignment','disposal') AND quantity < 0)
  OR kind = 'adjustment'),
 CONSTRAINT stock_movement_cost CHECK ((unit_cost IS NULL) = (currency IS NULL)),
 CONSTRAINT stock_movement_receipt_cost CHECK (kind <> 'receipt' OR unit_cost IS NOT NULL),
 CONSTRAINT stock_movement_source CHECK (source_type = 'manual' OR source_id IS NOT NULL),
 CONSTRAINT stock_movement_transfer CHECK
  ((kind IN ('transfer_out','transfer_in')) = (transfer_id IS NOT NULL))
);
CREATE INDEX stock_movement_item
 ON stock_movement(org_id, warehouse_id, item_id, occurred_at, id);
CREATE TRIGGER stock_movement_append_only BEFORE UPDATE OR DELETE ON stock_movement
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
CREATE TRIGGER stock_movement_append_only_truncate BEFORE TRUNCATE ON stock_movement
 FOR EACH STATEMENT EXECUTE FUNCTION raise_append_only();
ALTER TABLE stock_movement ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_movement FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stock_movement
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TABLE stock_balance (
 org_id uuid NOT NULL REFERENCES organization(id),
 warehouse_id uuid NOT NULL, item_id uuid NOT NULL,
 quantity NUMERIC(18,4) NOT NULL CHECK (quantity >= 0),
 updated_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (org_id, warehouse_id, item_id),
 FOREIGN KEY (org_id, warehouse_id) REFERENCES warehouse(org_id, id),
 FOREIGN KEY (org_id, item_id) REFERENCES catalogue_item(org_id, id)
);
ALTER TABLE stock_balance ENABLE ROW LEVEL SECURITY;
ALTER TABLE stock_balance FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON stock_balance
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

DOWNGRADE_SQL = """
DROP TABLE stock_balance;
DROP TABLE stock_movement;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    # irreversible: movements and balances recorded since upgrade have no earlier home; down drops them.
    connection.execute(DOWNGRADE_SQL)
