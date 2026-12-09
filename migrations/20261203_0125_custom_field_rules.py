"""Custom field rules: immutable versions per target, and a stamp on each computed value (E16-S05)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0125"
down_revision = "20261203_0123"

UPGRADE_SQL = """
CREATE TABLE custom_field_rule (
 id uuid PRIMARY KEY,
 org_id uuid NOT NULL REFERENCES organization(id),
 target_id uuid NOT NULL,
 version integer NOT NULL CHECK (version >= 1),
 expression jsonb CHECK (expression IS NULL OR jsonb_typeof(expression) = 'object'),
 operand_ids uuid[] NOT NULL DEFAULT '{}',
 created_at timestamptz NOT NULL DEFAULT now(),
 created_by uuid NOT NULL REFERENCES identity(id),
 UNIQUE (org_id, id),
 UNIQUE (org_id, target_id, version),
 FOREIGN KEY (org_id, target_id) REFERENCES custom_field_definition(org_id, id),
 CHECK (expression IS NOT NULL OR cardinality(operand_ids) = 0)
);
ALTER TABLE custom_field_rule ENABLE ROW LEVEL SECURITY;
ALTER TABLE custom_field_rule FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON custom_field_rule
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TRIGGER custom_field_rule_append_only BEFORE UPDATE OR DELETE ON custom_field_rule
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
ALTER TABLE custom_field_value
 ADD COLUMN computed jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(computed) = 'object');
"""

# irreversible: drops every rule version and every value's rule stamp; definitions and values stay.
DOWNGRADE_SQL = """
ALTER TABLE custom_field_value DROP COLUMN computed;
DROP TABLE custom_field_rule;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
