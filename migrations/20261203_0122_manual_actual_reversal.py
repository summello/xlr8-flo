"""E14-S11: reverse a posted manual actual (D-42); a reversed actual keeps its ledger entry."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0122"
down_revision = "20261203_0121"

UPGRADE_SQL = """
ALTER TABLE manual_actual
 ADD COLUMN reversal_entry_id bigint,
 ADD COLUMN reversed_by uuid REFERENCES identity(id),
 ADD COLUMN reversed_at timestamptz,
 ADD COLUMN reversal_reason text
  CONSTRAINT manual_actual_reversal_reason CHECK
  (reversal_reason IS NULL OR char_length(btrim(reversal_reason)) BETWEEN 10 AND 500),
 ADD FOREIGN KEY (org_id, reversal_entry_id) REFERENCES ledger_entry(org_id, id);
ALTER TABLE manual_actual DROP CONSTRAINT manual_actual_status_check,
 ADD CONSTRAINT manual_actual_status_check CHECK
  (status IN ('pending_approval','posted','rejected','withdrawn','reversed'));
ALTER TABLE manual_actual DROP CONSTRAINT manual_actual_check,
 ADD CONSTRAINT manual_actual_ledger_entry_check CHECK
  ((status IN ('posted','reversed')) = (ledger_entry_id IS NOT NULL));
ALTER TABLE manual_actual ADD CONSTRAINT manual_actual_reversal_shape CHECK (
 (status = 'reversed' AND reversal_entry_id IS NOT NULL AND reversed_by IS NOT NULL
   AND reversed_at IS NOT NULL AND reversal_reason IS NOT NULL)
 OR
 (status <> 'reversed' AND reversal_entry_id IS NULL AND reversed_by IS NULL
   AND reversed_at IS NULL AND reversal_reason IS NULL));
"""

# irreversible: down refuses (the restored status CHECK fails) while a `reversed` row exists;
# otherwise only the new columns and constraints go.
DOWNGRADE_SQL = """
ALTER TABLE manual_actual DROP CONSTRAINT manual_actual_reversal_shape;
ALTER TABLE manual_actual DROP CONSTRAINT manual_actual_ledger_entry_check,
 ADD CONSTRAINT manual_actual_check CHECK ((status = 'posted') = (ledger_entry_id IS NOT NULL));
ALTER TABLE manual_actual DROP CONSTRAINT manual_actual_status_check,
 ADD CONSTRAINT manual_actual_status_check CHECK
  (status IN ('pending_approval','posted','rejected','withdrawn'));
ALTER TABLE manual_actual
 DROP COLUMN reversal_entry_id, DROP COLUMN reversed_by, DROP COLUMN reversed_at,
 DROP COLUMN reversal_reason;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
