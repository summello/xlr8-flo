"""30-day trials (E30-S09): one claim per person, an end date per tenant, a plan.

Revision ID: 20261226_0158
Revises: 20261226_0157

Downgrade refuses while any organization is on plan `trial`; it then forgets every claim and
every sign-in attempt's details.
"""

from __future__ import annotations

from flo.kernel.migrate import MigrationConnection

revision = "20261226_0158"
down_revision = "20261226_0157"

# `trial_claim` is pre-tenant, like identity_external: no org_id, no RLS. It outlives the tenant.
UPGRADE_SQL = """
CREATE TABLE trial_claim (
 id uuid PRIMARY KEY,
 email_hash text NOT NULL UNIQUE,
 subject_hash text UNIQUE,
 created_at timestamptz NOT NULL
);
INSERT INTO plan VALUES ('trial', 3, 10, 100000000, 100);
ALTER TABLE organization_code
 ADD COLUMN trial_ends_at timestamptz,
 ADD COLUMN suspended_by_trial boolean NOT NULL DEFAULT false,
 ADD CONSTRAINT organization_code_trial_suspension
 CHECK (NOT suspended_by_trial OR suspended_at IS NOT NULL);
ALTER TABLE oidc_login
 ADD COLUMN subject text,
 ADD COLUMN email text,
 ADD COLUMN full_name text,
 ADD COLUMN verified_at timestamptz,
 ADD COLUMN completed_at timestamptz;
CREATE INDEX oidc_login_browser ON oidc_login (browser_hash);
"""

DOWNGRADE_SQL = """
DO $$ BEGIN
 IF EXISTS (SELECT 1 FROM organization_code WHERE plan_code = 'trial') THEN
  RAISE EXCEPTION 'cannot downgrade: an organization is on the trial plan';
 END IF;
END $$;
DROP INDEX oidc_login_browser;
ALTER TABLE oidc_login
 DROP COLUMN subject, DROP COLUMN email, DROP COLUMN full_name,
 DROP COLUMN verified_at, DROP COLUMN completed_at;
ALTER TABLE organization_code
 DROP CONSTRAINT organization_code_trial_suspension,
 DROP COLUMN suspended_by_trial,
 DROP COLUMN trial_ends_at;
DELETE FROM plan WHERE code = 'trial';
DROP TABLE trial_claim;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
