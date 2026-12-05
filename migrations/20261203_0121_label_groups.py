"""Label groups, tags and document tags: scoped, retire-not-delete (E16-S07, TAG-004..014)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0121"
down_revision = "20261203_0120"

UPGRADE_SQL = """
CREATE TABLE label_group (
 id uuid PRIMARY KEY,
 org_id uuid NOT NULL REFERENCES organization(id),
 name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
 help_text text CHECK (char_length(help_text) BETWEEN 1 AND 500),
 selection text NOT NULL CHECK (selection IN ('single','multi')),
 document_types text[] NOT NULL,
 required_on text[] NOT NULL DEFAULT '{}',
 reportable boolean NOT NULL DEFAULT false,
 sensitive boolean NOT NULL DEFAULT false,
 read_permission text,
 edit_permission text,
 unit_id uuid,
 created_at timestamptz NOT NULL DEFAULT now(),
 created_by uuid NOT NULL REFERENCES identity(id),
 retired_at timestamptz,
 retired_by uuid REFERENCES identity(id),
 version integer NOT NULL DEFAULT 1,
 UNIQUE (org_id, id),
 FOREIGN KEY (org_id, unit_id) REFERENCES org_unit(org_id, id),
 CONSTRAINT label_group_document_types CHECK (cardinality(document_types) >= 1
  AND document_types <@ ARRAY['project','requisition','vendor','rfq','purchase_order']::text[]),
 CONSTRAINT label_group_required_applicable CHECK (required_on <@ document_types),
 CONSTRAINT label_group_restricted_not_reportable
  CHECK (NOT (reportable AND (sensitive OR read_permission IS NOT NULL))),
 CHECK ((retired_at IS NULL) = (retired_by IS NULL))
);
CREATE UNIQUE INDEX label_group_name ON label_group (org_id, lower(name));
CREATE TABLE label_tag (
 id uuid PRIMARY KEY,
 org_id uuid NOT NULL REFERENCES organization(id),
 group_id uuid NOT NULL,
 name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 60),
 created_at timestamptz NOT NULL DEFAULT now(),
 created_by uuid NOT NULL REFERENCES identity(id),
 retired_at timestamptz,
 retired_by uuid REFERENCES identity(id),
 version integer NOT NULL DEFAULT 1,
 UNIQUE (org_id, id),
 UNIQUE (org_id, group_id, id),
 FOREIGN KEY (org_id, group_id) REFERENCES label_group(org_id, id),
 CHECK ((retired_at IS NULL) = (retired_by IS NULL))
);
CREATE UNIQUE INDEX label_tag_name ON label_tag (org_id, group_id, lower(name));
CREATE TABLE document_tag (
 org_id uuid NOT NULL REFERENCES organization(id),
 document_type text NOT NULL
  CHECK (document_type IN ('project','requisition','vendor','rfq','purchase_order')),
 document_id uuid NOT NULL,
 group_id uuid NOT NULL,
 tag_id uuid NOT NULL,
 PRIMARY KEY (org_id, document_type, document_id, tag_id),
 FOREIGN KEY (org_id, group_id, tag_id) REFERENCES label_tag(org_id, group_id, id)
);
CREATE INDEX document_tag_tag ON document_tag (org_id, tag_id);
CREATE TRIGGER label_group_no_delete BEFORE DELETE ON label_group
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
CREATE TRIGGER label_tag_no_delete BEFORE DELETE ON label_tag
 FOR EACH ROW EXECUTE FUNCTION raise_append_only();
ALTER TABLE label_group ENABLE ROW LEVEL SECURITY;
ALTER TABLE label_group FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON label_group
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
ALTER TABLE label_tag ENABLE ROW LEVEL SECURITY;
ALTER TABLE label_tag FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON label_tag
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
ALTER TABLE document_tag ENABLE ROW LEVEL SECURITY;
ALTER TABLE document_tag FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON document_tag
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

# irreversible: drops every label group, tag and document tag; raise_append_only() stays.
DOWNGRADE_SQL = """
DROP TABLE document_tag;
DROP TRIGGER label_tag_no_delete ON label_tag;
DROP TABLE label_tag;
DROP TRIGGER label_group_no_delete ON label_group;
DROP TABLE label_group;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
