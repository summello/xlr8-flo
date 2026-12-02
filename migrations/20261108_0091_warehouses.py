"""Warehouses, their locations, custodians and supported item categories (E14-S01)."""

from typing import Protocol

revision = "20261108_0091"
down_revision = "20261108_0090"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
CREATE TABLE warehouse (
 id uuid PRIMARY KEY, org_id uuid NOT NULL REFERENCES organization(id),
 unit_id uuid NOT NULL,
 code text NOT NULL CHECK (code ~ '^[A-Z0-9][A-Z0-9_-]{0,29}$'),
 name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
 active boolean NOT NULL DEFAULT true,
 row_version int NOT NULL DEFAULT 1,
 created_by uuid NOT NULL REFERENCES identity(id),
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (org_id, code), UNIQUE (org_id, id),
 FOREIGN KEY (org_id, unit_id) REFERENCES org_unit(org_id, id)
);
CREATE INDEX warehouse_org_unit ON warehouse(org_id, unit_id);
ALTER TABLE warehouse ENABLE ROW LEVEL SECURITY;
ALTER TABLE warehouse FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON warehouse
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TABLE warehouse_location (
 id uuid PRIMARY KEY, org_id uuid NOT NULL REFERENCES organization(id),
 warehouse_id uuid NOT NULL,
 code text NOT NULL CHECK (code ~ '^[A-Z0-9][A-Z0-9_-]{0,29}$'),
 name text NOT NULL CHECK (char_length(name) BETWEEN 1 AND 200),
 active boolean NOT NULL DEFAULT true,
 UNIQUE (org_id, warehouse_id, code), UNIQUE (org_id, id),
 FOREIGN KEY (org_id, warehouse_id) REFERENCES warehouse(org_id, id)
);
ALTER TABLE warehouse_location ENABLE ROW LEVEL SECURITY;
ALTER TABLE warehouse_location FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON warehouse_location
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TABLE warehouse_custodian (
 org_id uuid NOT NULL REFERENCES organization(id),
 warehouse_id uuid NOT NULL,
 user_id uuid NOT NULL REFERENCES identity(id),
 added_by uuid NOT NULL REFERENCES identity(id),
 added_at timestamptz NOT NULL DEFAULT now(),
 PRIMARY KEY (org_id, warehouse_id, user_id),
 FOREIGN KEY (org_id, warehouse_id) REFERENCES warehouse(org_id, id)
);
ALTER TABLE warehouse_custodian ENABLE ROW LEVEL SECURITY;
ALTER TABLE warehouse_custodian FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON warehouse_custodian
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
CREATE TABLE warehouse_category (
 org_id uuid NOT NULL REFERENCES organization(id),
 warehouse_id uuid NOT NULL,
 category_code text NOT NULL,
 PRIMARY KEY (org_id, warehouse_id, category_code),
 FOREIGN KEY (org_id, warehouse_id) REFERENCES warehouse(org_id, id)
);
ALTER TABLE warehouse_category ENABLE ROW LEVEL SECURITY;
ALTER TABLE warehouse_category FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON warehouse_category
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

DOWNGRADE_SQL = """
DROP TABLE warehouse_category;
DROP TABLE warehouse_custodian;
DROP TABLE warehouse_location;
DROP TABLE warehouse;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    # irreversible: warehouses created since upgrade have no earlier home; down drops them.
    connection.execute(DOWNGRADE_SQL)
