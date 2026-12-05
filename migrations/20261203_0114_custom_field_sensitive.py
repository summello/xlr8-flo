"""Sensitive custom fields; a sensitive or read-restricted field is never searchable (E16-S03)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0114"
down_revision = "20261203_0113"

UPGRADE_SQL = """
ALTER TABLE custom_field_definition
 ADD COLUMN sensitive boolean NOT NULL DEFAULT false,
 ADD CONSTRAINT custom_field_definition_restricted_not_searchable
  CHECK (NOT (searchable AND (sensitive OR read_permission IS NOT NULL)));
"""

# irreversible: forgets which fields were sensitive (definitions and values are kept).
DOWNGRADE_SQL = """
ALTER TABLE custom_field_definition DROP CONSTRAINT custom_field_definition_restricted_not_searchable;
ALTER TABLE custom_field_definition DROP COLUMN sensitive;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
