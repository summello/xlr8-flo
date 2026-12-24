"""The demo flag: up, down, up, and existing code rows keep their values (E18-S09)."""

from uuid import uuid4

import psycopg
import pytest

from flo.kernel.migrate import discover_migrations
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database


def test_the_demo_flag_migration_preserves_code_rows(empty_database):
    revisions = discover_migrations(MIGRATIONS)
    flag = next(r for r in revisions if r.path.name.endswith("_demo_flag.py"))
    with psycopg.connect(empty_database, autocommit=True) as conn:
        for revision in revisions:
            if revision is flag:
                break
            revision.upgrade(conn)
        org = uuid4()
        conn.execute("SET session_replication_role = replica")  # a code row needs no parents here
        conn.execute(
            "INSERT INTO organization_code (code, org_id, display_name, tenant_label) "
            "VALUES ('KEEP', %s, 'Kept Co', 'Label')",
            (org,),
        )
        kept = "SELECT code, org_id, display_name, tenant_label FROM organization_code"
        for _ in range(2):  # down then up again
            flag.upgrade(conn)
            assert conn.execute(kept).fetchall() == [("KEEP", org, "Kept Co", "Label")]
            assert conn.execute("SELECT is_demo FROM organization_code").fetchone() == (False,)
            flag.downgrade(conn)
            assert conn.execute(kept).fetchall() == [("KEEP", org, "Kept Co", "Label")]
            with pytest.raises(psycopg.errors.UndefinedColumn):
                conn.execute("SELECT is_demo FROM organization_code")
