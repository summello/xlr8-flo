"""Project custom fields flow into new requisitions and purchase orders (E16-S04, CUS-004)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0115"
down_revision = "20261203_0114"

UPGRADE_SQL = """
ALTER TABLE custom_field_definition
 ADD COLUMN propagate_from uuid,
 ADD CONSTRAINT custom_field_definition_propagate_from_fk
  FOREIGN KEY (org_id, propagate_from) REFERENCES custom_field_definition(org_id, id),
 ADD CONSTRAINT custom_field_definition_propagation_target
  CHECK (propagate_from IS NULL OR document_type IN ('requisition', 'purchase_order'));
"""

# irreversible: forgets the propagation rules (definitions and every stored value are kept).
DOWNGRADE_SQL = """
ALTER TABLE custom_field_definition DROP CONSTRAINT custom_field_definition_propagation_target;
ALTER TABLE custom_field_definition DROP CONSTRAINT custom_field_definition_propagate_from_fk;
ALTER TABLE custom_field_definition DROP COLUMN propagate_from;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
