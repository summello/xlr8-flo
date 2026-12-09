"""Custom field definitions: typed, scoped, effective-dated, retire-not-delete (E16-S01, D-12)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261108_0093"
down_revision = "20261108_0092"

UPGRADE_SQL = """
CREATE TABLE custom_field_definition (
 id uuid PRIMARY KEY,
 org_id uuid NOT NULL REFERENCES organization(id),
 document_type text NOT NULL CHECK (document_type IN
  ('project','requisition','requisition_line','vendor','rfq','purchase_order',
   'purchase_order_line')),
 key text NOT NULL CHECK (key ~ '^[a-z][a-z0-9_]{0,62}$'),
 field_type text NOT NULL CHECK (field_type IN
  ('text','number','money','date','datetime','boolean','single_select','multi_select',
   'reference')),
 label text NOT NULL,
 help_text text NOT NULL,
 required boolean NOT NULL DEFAULT false,
 default_value jsonb,
 validation jsonb NOT NULL DEFAULT '{}',
 unit_id uuid,
 effective_from date NOT NULL,
 effective_to date,
 display_order integer NOT NULL DEFAULT 0 CHECK (display_order BETWEEN 0 AND 10000),
 read_permission text,
 edit_permission text,
 searchable boolean NOT NULL DEFAULT false,
 reportable boolean NOT NULL DEFAULT false,
 created_at timestamptz NOT NULL DEFAULT now(),
 created_by uuid NOT NULL REFERENCES identity(id),
 retired_at timestamptz,
 retired_by uuid REFERENCES identity(id),
 version integer NOT NULL DEFAULT 1,
 UNIQUE (org_id, id),
 UNIQUE (org_id, document_type, key),
 FOREIGN KEY (org_id, unit_id) REFERENCES org_unit(org_id, id),
 CHECK (effective_to IS NULL OR effective_to >= effective_from),
 CHECK ((retired_at IS NULL) = (retired_by IS NULL))
);
CREATE TRIGGER custom_field_definition_no_delete
 BEFORE DELETE ON custom_field_definition
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
ALTER TABLE custom_field_definition ENABLE ROW LEVEL SECURITY;
ALTER TABLE custom_field_definition FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON custom_field_definition
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: dropping the table loses every custom field definition; raise_append_only() stays.
DOWNGRADE_SQL = """
DROP TRIGGER custom_field_definition_no_delete ON custom_field_definition;
DROP TABLE custom_field_definition;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
