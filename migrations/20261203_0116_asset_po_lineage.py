"""An asset bought on a purchase order keeps its lineage and cost forever (E14-S06, AUD-007)."""

from typing import Protocol

revision = "20261203_0116"
down_revision = "20261203_0115"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
CREATE FUNCTION fixed_asset_po_lineage() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF (OLD.po_id IS NULL AND NEW.po_id IS NOT NULL) OR (OLD.po_id IS NOT NULL AND (
  NEW.po_id, NEW.po_line_no, NEW.purchase_cost, NEW.currency, NEW.project_id, NEW.unit_id)
  IS DISTINCT FROM (
  OLD.po_id, OLD.po_line_no, OLD.purchase_cost, OLD.currency, OLD.project_id, OLD.unit_id))
 THEN
  RAISE EXCEPTION 'po_sourced_locked' USING ERRCODE = 'check_violation';
 END IF;
 RETURN NEW;
END $$;
CREATE TRIGGER fixed_asset_po_lineage BEFORE UPDATE ON fixed_asset
 FOR EACH ROW EXECUTE FUNCTION fixed_asset_po_lineage();
"""

DOWNGRADE_SQL = """
DROP TRIGGER fixed_asset_po_lineage ON fixed_asset;
DROP FUNCTION fixed_asset_po_lineage();
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
