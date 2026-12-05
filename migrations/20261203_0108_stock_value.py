"""Weighted-average stock value on every movement and balance (E14-S04, D-28)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0108"
down_revision = "20261203_0107"

# Movements are append-only and M4 is unreleased: nothing is back-filled, so existing rows refuse.
UPGRADE_SQL = """
DO $$
DECLARE org uuid;
BEGIN
 FOR org IN SELECT id FROM organization LOOP
  PERFORM set_config('app.org_id', org::text, true);
  IF EXISTS (SELECT 1 FROM stock_movement WHERE org_id = org) THEN
   RAISE EXCEPTION 'stock_movement has rows: valuation cannot be back-filled';
  END IF;
 END LOOP;
END $$;
ALTER TABLE stock_movement
 ADD COLUMN value NUMERIC(18,4), ADD COLUMN value_currency char(3),
 ADD CONSTRAINT stock_movement_value_currency
  CHECK ((value IS NULL) = (value_currency IS NULL)),
 ADD CONSTRAINT stock_movement_value_sign CHECK (
  (kind IN ('receipt','transfer_in','return') AND value >= 0)
  OR (kind IN ('transfer_out','assignment','disposal') AND value <= 0)
  OR kind = 'adjustment');
ALTER TABLE stock_balance
 ADD COLUMN value NUMERIC(18,4) NOT NULL DEFAULT 0 CHECK (value >= 0),
 ADD COLUMN currency char(3),
 ADD CONSTRAINT stock_balance_empty_value CHECK (quantity > 0 OR value = 0);
"""

DOWNGRADE_SQL = """
ALTER TABLE stock_balance
 DROP CONSTRAINT stock_balance_empty_value, DROP COLUMN value, DROP COLUMN currency;
ALTER TABLE stock_movement
 DROP CONSTRAINT stock_movement_value_sign, DROP CONSTRAINT stock_movement_value_currency,
 DROP COLUMN value, DROP COLUMN value_currency;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    # irreversible: recorded stock values have no earlier home; down drops them.
    connection.execute(DOWNGRADE_SQL)
