"""Billing hookpoint on the tenant record (E18-S05, TEN-006). No processor, no behaviour.

Revision ID: 20261212_0143
Revises: 20261212_0142
"""

from flo.kernel.migrate import MigrationConnection

revision = "20261212_0143"
down_revision = "20261212_0142"

UPGRADE_SQL = """
ALTER TABLE organization_code
 ADD COLUMN billing_status text NOT NULL DEFAULT 'none'
   CHECK (billing_status IN ('none','active','past_due','cancelled')),
 ADD COLUMN billing_period_start date,
 ADD COLUMN billing_period_end date,
 ADD CONSTRAINT organization_code_billing_period CHECK (
   (billing_period_start IS NULL) = (billing_period_end IS NULL)
   AND billing_period_end >= billing_period_start),
 ADD CONSTRAINT organization_code_billed_has_period CHECK (
   billing_status NOT IN ('active','past_due') OR billing_period_start IS NOT NULL);
"""

# irreversible: recorded billing status and periods are discarded.
DOWNGRADE_SQL = """
ALTER TABLE organization_code
 DROP COLUMN billing_status, DROP COLUMN billing_period_start, DROP COLUMN billing_period_end;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
