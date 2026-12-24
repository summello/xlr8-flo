"""E19-S12: the migration login creates, the API login owns (SEC-001, ASVS V13.2.2)."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import flo.kernel.identity  # noqa: F401  # first: throttle alone hits an import cycle
from flo.kernel.migrate import Revision, RevisionApplyError, apply_migrations, discover_migrations

MIGRATIONS = Path(__file__).resolve().parents[4] / "migrations"
NOT_OWNED = (
    "SELECT relname FROM pg_class WHERE relnamespace = 'public'::regnamespace "
    "AND relkind IN ('r', 'p', 'v', 'm', 'S') AND pg_get_userbyid(relowner) <> %s"
)


@contextmanager
def two_logins() -> Iterator[tuple[str, str, str, str]]:
    """A fresh database in the arrangement of infra/SETUP.md: owner, migrator, and their URLs."""

    url = os.environ["TEST_DATABASE_URL"].replace("postgresql+psycopg://", "postgresql://", 1)
    suffix = uuid4().hex[:12]
    database, owner, migrator = f"flo_own_{suffix}", f"own_api_{suffix}", f"own_app_{suffix}"
    params = conninfo_to_dict(url)
    params["dbname"] = database
    password = uuid4().hex
    with psycopg.connect(url, autocommit=True) as admin:

        def run(text: str, *names: str) -> None:
            admin.execute(sql.SQL(text).format(*map(sql.Identifier, names)))

        try:
            for role, bypass in ((owner, "NOBYPASSRLS"), (migrator, "BYPASSRLS")):
                admin.execute(
                    sql.SQL("CREATE ROLE {} LOGIN NOSUPERUSER " + bypass + " PASSWORD {}").format(
                        sql.Identifier(role), sql.Literal(password)
                    )
                )
            run("GRANT {} TO {} WITH INHERIT TRUE, SET TRUE", owner, migrator)
            run("CREATE DATABASE {}", database)
            # btree_gist (0014) needs it, as the database owner has in production.
            run("GRANT CREATE ON DATABASE {} TO {}, {}", database, owner, migrator)
            with psycopg.connect(make_conninfo(**params), autocommit=True) as inside:
                inside.execute(
                    sql.SQL("GRANT CREATE, USAGE ON SCHEMA public TO {}, {}").format(
                        sql.Identifier(owner), sql.Identifier(migrator)
                    )
                )
            yield (
                owner,
                make_conninfo(**{**params, "user": owner, "password": password}),
                make_conninfo(**{**params, "user": migrator, "password": password}),
                make_conninfo(**params),
            )
        finally:
            run("DROP DATABASE IF EXISTS {} WITH (FORCE)", database)
            run("DROP ROLE IF EXISTS {}", migrator)
            run("DROP ROLE IF EXISTS {}", owner)


def test_everything_a_migration_creates_belongs_to_the_owner_login():
    chain = discover_migrations(MIGRATIONS)
    with two_logins() as (owner, _, migrator_url, admin_url):
        with psycopg.connect(admin_url, autocommit=True) as admin:
            admin.execute("CREATE TABLE schema_migration (revision text PRIMARY KEY, "
                          "applied_at timestamptz NOT NULL DEFAULT now())")  # fmt: skip
            admin.execute(
                sql.SQL("ALTER TABLE schema_migration OWNER TO {}").format(sql.Identifier(owner))
            )

        assert len(apply_migrations(chain, migrator_url)) == len(chain)
        with psycopg.connect(admin_url) as admin:
            assert admin.execute(NOT_OWNED, (owner,)).fetchall() == []
        assert apply_migrations(chain, migrator_url) == ()


def test_a_cross_tenant_migration_needs_the_migration_login():
    """Why there are two logins: the API login cannot run the chain."""

    chain = discover_migrations(MIGRATIONS)
    with two_logins() as (_, owner_url, migrator_url, _admin):
        with pytest.raises(RevisionApplyError) as refused:
            apply_migrations(chain, owner_url)
        # 0013 is the first to read `role` across tenants; RLS, not a missing grant, stops it.
        assert refused.value.revision == "20260826_0013"
        assert refused.value.exception_type == "UndefinedObject"

        assert apply_migrations(chain, migrator_url)[0] == refused.value.revision


def test_a_single_login_never_reassigns(monkeypatch):
    statements: list[str] = []
    execute = psycopg.Connection.execute

    def recording(connection, query, *args, **kwargs):
        statements.append(str(query))
        return execute(connection, query, *args, **kwargs)

    revision = Revision(
        revision="r1",
        down_revision=None,
        path=Path("r1.py"),
        upgrade=lambda connection: connection.execute("CREATE TABLE made (id int)"),
        downgrade=lambda connection: None,
    )
    with two_logins() as (_, owner_url, _migrator, _admin):
        monkeypatch.setattr(psycopg.Connection, "execute", recording)
        assert apply_migrations((revision,), owner_url) == ("r1",)

    assert any("made" in statement for statement in statements)
    assert not any("REASSIGN" in statement for statement in statements)
