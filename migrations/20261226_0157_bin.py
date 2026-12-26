"""Who deleted a draft and when, and the way a workflow version leaves `deleted` (E30-S03)."""

from typing import Protocol

revision = "20261226_0157"
down_revision = "20261225_0155"


class MigrationConnection(Protocol):
    def execute(self, query: str) -> object: ...


def _trigger_function(restore_branch: str) -> str:
    return f"""
CREATE OR REPLACE FUNCTION workflow_version_immutable() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
 IF TG_OP = 'DELETE' THEN
  IF OLD.status = 'draft' THEN RETURN OLD; END IF;
 ELSIF OLD.status = 'draft' THEN
  IF NEW.row_version > OLD.row_version THEN RETURN NEW; END IF;
 ELSIF OLD.status = 'published' AND NEW.status = 'superseded'
  AND (to_jsonb(NEW) - 'status') = (to_jsonb(OLD) - 'status') THEN
  RETURN NEW;
 {restore_branch}END IF;
 RAISE EXCEPTION 'workflow version is immutable' USING ERRCODE = '55000';
END;
$$;
"""


# A restore changes status, the counter and the two deletion columns, and nothing else.
_RESTORE = """ELSIF OLD.status = 'deleted' AND NEW.status = 'draft'
  AND NEW.row_version = OLD.row_version + 1
  AND NEW.deleted_at IS NULL AND NEW.deleted_by IS NULL
  AND (to_jsonb(NEW) - '{status,row_version,deleted_at,deleted_by}'::text[])
    = (to_jsonb(OLD) - '{status,row_version,deleted_at,deleted_by}'::text[]) THEN
  RETURN NEW;
 """

_TABLES = ("requisition", "project", "workflow_version")

UPGRADE_SQL = "".join(
    f"ALTER TABLE {table} ADD COLUMN deleted_at timestamptz, "
    "ADD COLUMN deleted_by uuid REFERENCES identity(id);\n"
    for table in _TABLES
) + _trigger_function(_RESTORE)

DOWNGRADE_SQL = _trigger_function("") + "".join(
    f"ALTER TABLE {table} DROP COLUMN deleted_at, DROP COLUMN deleted_by;\n" for table in _TABLES
)


def upgrade(connection: MigrationConnection) -> None:
    connection.execute(UPGRADE_SQL)


def downgrade(connection: MigrationConnection) -> None:
    connection.execute(DOWNGRADE_SQL)
