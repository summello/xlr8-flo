"""Fixed-asset register: one row per asset, owned by a BU/OU (E14-S05)."""

from typing import Protocol

revision = "20261203_0107"
down_revision = "20261203_0103"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


UPGRADE_SQL = """
CREATE TABLE fixed_asset (
 id uuid PRIMARY KEY, org_id uuid NOT NULL REFERENCES organization(id),
 unit_id uuid NOT NULL,
 asset_number text NOT NULL,
 description text NOT NULL CHECK (char_length(description) BETWEEN 1 AND 500),
 category_code text, status_code text,
 project_id uuid, po_id uuid, po_line_no int,
 purchase_cost NUMERIC(18,4) CHECK (purchase_cost >= 0),
 currency char(3),
 acquisition_date date,
 location_id uuid,
 custodian_id uuid REFERENCES identity(id),
 serial_number text CHECK (char_length(serial_number) BETWEEN 1 AND 100),
 row_version int NOT NULL DEFAULT 1,
 created_by uuid NOT NULL REFERENCES identity(id),
 created_at timestamptz NOT NULL DEFAULT now(),
 updated_at timestamptz NOT NULL DEFAULT now(),
 UNIQUE (org_id, unit_id, asset_number), UNIQUE (org_id, id),
 CHECK ((po_id IS NULL) = (po_line_no IS NULL)),
 CHECK ((purchase_cost IS NULL) = (currency IS NULL)),
 FOREIGN KEY (org_id, unit_id) REFERENCES org_unit(org_id, id),
 FOREIGN KEY (org_id, project_id) REFERENCES project(org_id, id),
 FOREIGN KEY (org_id, po_id) REFERENCES purchase_order(org_id, id),
 FOREIGN KEY (po_id, po_line_no) REFERENCES po_line(po_id, line_no),
 FOREIGN KEY (org_id, location_id) REFERENCES warehouse_location(org_id, id)
);
CREATE INDEX fixed_asset_org_unit ON fixed_asset(org_id, unit_id);
ALTER TABLE fixed_asset ENABLE ROW LEVEL SECURITY;
ALTER TABLE fixed_asset FORCE ROW LEVEL SECURITY;
CREATE POLICY tenant_isolation ON fixed_asset
 USING (org_id = current_setting('app.org_id')::uuid)
 WITH CHECK (org_id = current_setting('app.org_id')::uuid);
"""

DOWNGRADE_SQL = "DROP TABLE fixed_asset;"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    # irreversible: assets created since upgrade have no earlier home; down drops them.
    connection.execute(DOWNGRADE_SQL)
