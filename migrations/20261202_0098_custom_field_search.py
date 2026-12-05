"""Custom field values, their search projection and the per-field counter (E16-S02, D-12)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261202_0098"
down_revision = "20261202_0097"

UPGRADE_SQL = """
-- pg_trgm is a trusted stock extension (Postgres 13+); no migration enables it yet.
CREATE EXTENSION IF NOT EXISTS pg_trgm;
ALTER TABLE custom_field_definition
 ADD COLUMN values_count integer NOT NULL DEFAULT 0 CHECK (values_count >= 0);
CREATE TABLE custom_field_value (
 org_id uuid NOT NULL REFERENCES organization(id),
 document_type text NOT NULL CHECK (document_type IN ('project','requisition','requisition_line',
  'vendor','rfq','purchase_order','purchase_order_line')),
 document_id uuid NOT NULL,
 line_no integer NOT NULL DEFAULT 0,
 fields jsonb NOT NULL DEFAULT '{}' CHECK (jsonb_typeof(fields) = 'object'),
 PRIMARY KEY (org_id, document_type, document_id, line_no),
 CHECK ((document_type = 'purchase_order_line' AND line_no >= 1)
     OR (document_type <> 'purchase_order_line' AND line_no = 0))
);
CREATE INDEX custom_field_value_fields ON custom_field_value USING gin (fields jsonb_path_ops);
ALTER TABLE custom_field_value ENABLE ROW LEVEL SECURITY;
ALTER TABLE custom_field_value FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON custom_field_value
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TABLE custom_field_search (
 org_id uuid NOT NULL,
 field_id uuid NOT NULL,
 document_type text NOT NULL,
 document_id uuid NOT NULL,
 line_no integer NOT NULL,
 value_norm text CHECK (char_length(value_norm) <= 600),
 value_num numeric,
 value_ccy char(3),  -- money only: the stored value's own currency
 value_date date,
 PRIMARY KEY (org_id, field_id, document_id, line_no),
 FOREIGN KEY (org_id, field_id) REFERENCES custom_field_definition(org_id, id),
 FOREIGN KEY (org_id, document_type, document_id, line_no)
  REFERENCES custom_field_value(org_id, document_type, document_id, line_no) ON DELETE CASCADE,
 CHECK (num_nonnulls(value_norm, value_num, value_date) = 1),
 -- currency only beside an amount
 CHECK (value_ccy IS NULL OR (value_num IS NOT NULL AND value_ccy ~ '^[A-Z]{3}$'))
);
CREATE INDEX custom_field_search_norm ON custom_field_search
 (org_id, field_id, value_norm text_pattern_ops) WHERE value_norm IS NOT NULL;
CREATE INDEX custom_field_search_num ON custom_field_search
 (org_id, field_id, value_ccy, value_num) WHERE value_num IS NOT NULL;
CREATE INDEX custom_field_search_date ON custom_field_search
 (org_id, field_id, value_date) WHERE value_date IS NOT NULL;
CREATE INDEX custom_field_search_trgm ON custom_field_search USING gin (value_norm gin_trgm_ops);
ALTER TABLE custom_field_search ENABLE ROW LEVEL SECURITY;
ALTER TABLE custom_field_search FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON custom_field_search
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: dropping the tables loses every stored custom field value; pg_trgm stays installed.
DOWNGRADE_SQL = """
DROP TABLE custom_field_search;
DROP TABLE custom_field_value;
ALTER TABLE custom_field_definition DROP COLUMN values_count;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
