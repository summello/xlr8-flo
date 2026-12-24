"""E19-S12: connections opened by application code log in as a role RLS applies to (TEN-010).

The test login is a superuser, so without this a query that forgets its tenant scope passes
every test. There is no flag and no environment variable that turns it off.
"""

from __future__ import annotations

import os
import sys
from functools import cache
from pathlib import Path
from typing import Any

import psycopg
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict

ROLE = "flo_test_api"
_APPLICATION = str(Path(__file__).resolve().parents[1] / "src" / "flo") + os.sep
_EXEMPT = _APPLICATION + os.path.join("kernel", "migrate.py")
_URL = (os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or "").replace(
    "postgresql+psycopg://", "postgresql://", 1
)


@cache
def ensure_role() -> None:
    """The cluster-wide role. Lanes share one cluster: losing the race to create it is fine."""
    with psycopg.connect(_URL, autocommit=True) as connection:
        connection.execute(
            sql.SQL(
                "DO $$ BEGIN CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS; "
                "EXCEPTION WHEN duplicate_object OR unique_violation THEN NULL; END $$"
            ).format(sql.Identifier(ROLE))
        )


def hand_over(conninfo: str) -> None:
    """Give the restricted role every table, view and sequence in public, as production does.

    Except schema_migration, which the application never reads: migrate.py hands new objects to
    its owner, and Postgres refuses REASSIGN OWNED BY the superuser the tests migrate as.
    """
    ensure_role()
    with psycopg.connect(conninfo, autocommit=True) as connection:
        role = sql.Identifier(ROLE)
        # Tables first: a serial or identity sequence follows its table and cannot move alone.
        for kinds, keyword in (
            (["r", "p"], "TABLE"),
            (["v"], "VIEW"),
            (["m"], "MATERIALIZED VIEW"),
            (["S"], "SEQUENCE"),
        ):
            names = connection.execute(
                "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
                "AND relkind::text = ANY(%s) AND relowner <> %s::regrole "
                "AND relname <> 'schema_migration'",
                (kinds, ROLE),
            ).fetchall()
            for (name,) in names:
                connection.execute(
                    sql.SQL("ALTER {} public.{} OWNER TO {}").format(
                        sql.SQL(keyword), sql.Identifier(name), role
                    )
                )
    own_new_objects(conninfo)


_OWN_NEW_OBJECTS = """
GRANT CREATE, USAGE ON SCHEMA public TO flo_test_api;
CREATE SCHEMA IF NOT EXISTS flo_test_harness;
CREATE OR REPLACE FUNCTION flo_test_harness.own_new_objects() RETURNS event_trigger
LANGUAGE plpgsql AS $$
DECLARE created record;
BEGIN
    FOR created IN SELECT * FROM pg_event_trigger_ddl_commands()
        WHERE schema_name = 'public' AND command_tag LIKE 'CREATE%'
        AND object_type IN ('table', 'view', 'materialized view', 'sequence')
    LOOP
        -- The migration ledger stays with the test login (see hand_over).
        CONTINUE WHEN created.object_identity = 'public.schema_migration';
        -- A serial or identity sequence follows its table and cannot move alone.
        CONTINUE WHEN created.object_type = 'sequence' AND EXISTS (
            SELECT 1 FROM pg_depend WHERE objid = created.objid AND deptype IN ('a', 'i'));
        EXECUTE format(
            'ALTER %s %s OWNER TO flo_test_api', created.object_type, created.object_identity);
    END LOOP;
END $$;
DROP EVENT TRIGGER IF EXISTS flo_test_own_new_objects;
CREATE EVENT TRIGGER flo_test_own_new_objects ON ddl_command_end
    EXECUTE FUNCTION flo_test_harness.own_new_objects();
"""


def own_new_objects(conninfo: str = _URL) -> None:
    """For tables a test creates itself, outside the template or in a clone of it."""
    try:
        ensure_role()
        with psycopg.connect(conninfo) as connection:
            connection.execute(_OWN_NEW_OBJECTS)
    except psycopg.OperationalError:
        pass  # no server: the tests that need one fail or skip on their own


def _restricted(original: Any) -> Any:
    def connect(cls: Any, conninfo: str = "", **kwargs: Any) -> Any:
        caller = sys._getframe(1).f_code.co_filename
        if caller.startswith(_APPLICATION) and caller != _EXEMPT:
            ensure_role()
            options = kwargs.get("options") or conninfo_to_dict(conninfo).get("options") or ""
            kwargs["options"] = f"{options} -c role={ROLE}".strip()
        # For AsyncConnection this returns the coroutine the caller awaits.
        return original.__func__(cls, conninfo, **kwargs)

    return classmethod(connect)


def install() -> None:
    for owner in (psycopg.Connection, psycopg.AsyncConnection):
        owner.connect = _restricted(owner.__dict__["connect"])  # type: ignore[method-assign,assignment]
    psycopg.connect = psycopg.Connection.connect
