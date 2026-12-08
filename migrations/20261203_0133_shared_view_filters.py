"""Tag filters on shared views (E16-S13, TAG-016)."""

from flo.kernel.migrate import MigrationConnection

revision = "20261203_0133"
down_revision = "20261203_0132"


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(
        """ALTER TABLE shared_view
         ADD COLUMN tag_ids uuid[] NOT NULL DEFAULT '{}',
         ADD COLUMN no_value_ids uuid[] NOT NULL DEFAULT '{}',
         ADD CONSTRAINT shared_view_filter_limits
           CHECK (cardinality(tag_ids) <= 10 AND cardinality(no_value_ids) <= 5),
         ADD CONSTRAINT shared_view_filter_target CHECK (
           project_id IS NULL OR (cardinality(tag_ids) = 0 AND cardinality(no_value_ids) = 0))"""
    )


def downgrade(connection: MigrationConnection) -> None:
    # irreversible: drops every shared view's tag filters; the views themselves survive.
    connection.execute(
        """ALTER TABLE shared_view
         DROP CONSTRAINT shared_view_filter_target,
         DROP CONSTRAINT shared_view_filter_limits,
         DROP COLUMN no_value_ids,
         DROP COLUMN tag_ids"""
    )
