"""Per-person onboarding tour state on identity (E17-S08)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0126"
down_revision = "20261203_0125"

UPGRADE_SQL = """
ALTER TABLE identity
 ADD COLUMN onboarding_tour text NOT NULL DEFAULT 'pending',
 ADD CONSTRAINT identity_onboarding_tour_valid
  CHECK (onboarding_tour IN ('pending','dismissed','completed'));
"""

# irreversible: tour state is dropped by design (the 0101 / 0072 precedent).
DOWNGRADE_SQL = """
ALTER TABLE identity DROP CONSTRAINT identity_onboarding_tour_valid, DROP COLUMN onboarding_tour;
"""


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
