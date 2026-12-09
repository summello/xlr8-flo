"""Migration 0098: reversible on seeded data, CHECKs, keys and tenant isolation (E16-S02)."""

from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.errors import CheckViolation, ForeignKeyViolation, InsufficientPrivilege

from flo.kernel import migrate
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.conftest import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import admin_id, create

from .values_db import Db
from .values_db import db as db

TABLES = (
    "project",
    "requisition",
    "requisition_line",
    "vendor",
    "rfq",
    "purchase_order",
    "po_line",
    "custom_field_definition",
)


def seed(connection, org, actor):
    """One row per table; replica mode skips the document chains this migration never reads."""
    project, requisition, vendor, po, unit = (uuid4() for _ in range(5))
    statements = (
        (
            "INSERT INTO project(id,org_id,bu_id,number,name,owner_id,department_code,"
            "ledger_account_code,currency,created_by) "
            "VALUES (%s,%s,%s,'PRJ-1','P',%s,'D','L','USD',%s)",
            (project, org, unit, actor, actor),
        ),
        (
            "INSERT INTO requisition(id,org_id,number,title,requester_id,created_by,bu_id,"
            "project_id,standalone,currency) VALUES (%s,%s,'R-1','R',%s,%s,%s,%s,false,'USD')",
            (requisition, org, actor, actor, unit, project),
        ),
        (
            "INSERT INTO requisition_line(id,org_id,requisition_id,line_no,line_type,description,"
            "quantity,uom_code,unit_price,amount,currency) "
            "VALUES (%s,%s,%s,1,'item','x',1,'EA',1,1,'USD')",
            (uuid4(), org, requisition),
        ),
        (
            "INSERT INTO vendor(id,org_id,number,trading_name,legal_name,availability,created_by)"
            " VALUES (%s,%s,'V-1','V','V','global',%s)",
            (vendor, org, actor),
        ),
        (
            "INSERT INTO rfq(id,org_id,number,title,unit_id,currency,owner_id)"
            " VALUES (%s,%s,'RFQ-1','R',%s,'USD',%s)",
            (uuid4(), org, unit, actor),
        ),
        (
            "INSERT INTO purchase_order(id,org_id,number,unit_id,vendor_id,requisition_id,"
            "vendor_snapshot,award_id,currency,rate,bill_to,recipients,requester_id,created_by,"
            "requisition_version) VALUES (%s,%s,'PO-1',%s,%s,%s,'{}',%s,'USD','{}','{}','[]',"
            "%s,%s,1)",
            (po, org, unit, vendor, requisition, uuid4(), actor, actor),
        ),
        (
            "INSERT INTO po_line(org_id,po_id,line_no,award_id,rfq_line_id,vendor_id,"
            "requisition_id,requisition_line_id,description,uom_code,quantity,unit_price,"
            "project_id,price,tax,freight,line_total,budget_amount,budget_amount_project)"
            " VALUES (%s,%s,1,%s,%s,%s,%s,%s,'x','EA',1,1,%s,1,0,0,1,1,1)",
            (org, po, uuid4(), uuid4(), vendor, requisition, uuid4(), project),
        ),
    )
    with tenant_transaction(connection, Scope(org)):
        connection.execute("SET LOCAL session_replication_role = replica")
        for statement, params in statements:
            connection.execute(statement, params)
        for key in ("a", "b"):
            connection.execute(
                "INSERT INTO custom_field_definition (id, org_id, document_type, key,"
                " field_type, label, help_text, effective_from, created_by) VALUES"
                " (%s, %s, 'project', %s, 'text', 'x', 'x', '2026-01-01', %s)",
                (uuid4(), org, key, actor),
            )


def test_up_down_up_on_seeded_data(empty_database):
    revisions = [
        r for r in migrate.discover_migrations(MIGRATIONS) if r.revision <= "20261202_0098"
    ]
    story = revisions[-1]
    assert (story.revision, story.down_revision) == ("20261202_0098", "20261202_0097")
    migrate.apply_migrations(revisions[:-1], empty_database)
    with (
        psycopg.connect(empty_database, autocommit=True) as connection,
        correlation_context("cf-values-migration"),
    ):
        # The bootstrap reads only tables that exist before this story.
        tenant = create(connection)
        seed(connection, tenant.org_id, admin_id(connection))

        def counts():
            return {
                t: connection.execute(f"SELECT count(*) FROM {t}").fetchone()[0]  # noqa: S608
                for t in TABLES
            }

        def exists():
            return connection.execute(
                "SELECT to_regclass('custom_field_value') IS NOT NULL,"
                " to_regclass('custom_field_search') IS NOT NULL,"
                " EXISTS (SELECT 1 FROM information_schema.columns WHERE"
                " table_name = 'custom_field_definition' AND column_name = 'values_count')"
            ).fetchone()

        before = counts()
        assert before["custom_field_definition"] == 2 and all(before.values())
        story.upgrade(connection)
        assert counts() == before
        counted = "SELECT values_count FROM custom_field_definition"
        assert connection.execute(counted).fetchall() == [(0,), (0,)]
        trgm = "SELECT count(*) FROM pg_extension WHERE extname = 'pg_trgm'"
        assert connection.execute(trgm).fetchone() == (1,)
        story.downgrade(connection)
        assert exists() == (False, False, False)
        assert counts() == before
        story.upgrade(connection)
        assert exists() == (True, True, True)


VALUE = (
    "INSERT INTO custom_field_value (org_id, document_type, document_id, line_no, fields)"
    " VALUES (%s, %s, %s, %s, %s::jsonb)"
)
SEARCH = (
    "INSERT INTO custom_field_search (org_id, field_id, document_type, document_id, line_no,"
    " value_norm, value_num, value_ccy, value_date) VALUES (%s,%s,'project',%s,0,%s,%s,%s,%s)"
)


def test_table_checks_and_composite_keys(db: Db):
    mine = db.define("a", searchable=True).id
    theirs = db.define("a", searchable=True, org=db.org_b).id
    document = uuid4()

    def run(statement, params):
        with tenant_transaction(db.connection, db.scope()):
            db.connection.execute(statement, params)

    for document_type, line_no, fields in (
        ("project", 0, "[]"),
        ("purchase_order_line", 0, "{}"),
        ("requisition", 1, "{}"),
        ("invoice", 0, "{}"),
    ):
        with pytest.raises(CheckViolation):
            run(VALUE, (db.org, document_type, uuid4(), line_no, fields))
    run(VALUE, (db.org, "project", document, 0, "{}"))
    for typed in (
        ("x", 1, None, None),
        (None, None, None, None),
        ("x", None, "USD", None),
        (None, 1, "us1", None),
    ):
        with pytest.raises(CheckViolation):
            run(SEARCH, (db.org, mine, document, *typed))
    with pytest.raises(ForeignKeyViolation):
        run(SEARCH, (db.org, theirs, document, "x", None, None, None))
    with pytest.raises(ForeignKeyViolation):
        run(SEARCH, (db.org, mine, uuid4(), "x", None, None, None))


def test_row_level_security_on_both_tables(db: Db):
    field = db.define("a", searchable=True).id
    document = uuid4()
    db.set(document, {"a": "x"})
    connection = db.connection
    role = sql.Identifier("cf_values_rls_" + uuid4().hex)
    connection.execute(sql.SQL("CREATE ROLE {} NOLOGIN NOSUPERUSER NOBYPASSRLS").format(role))
    try:
        connection.execute(sql.SQL("GRANT USAGE ON SCHEMA public TO {}").format(role))
        connection.execute(
            sql.SQL("GRANT SELECT, INSERT ON custom_field_value, custom_field_search TO {}").format(
                role
            )
        )
        connection.execute(sql.SQL("SET ROLE {}").format(role))
        for table in ("custom_field_value", "custom_field_search"):
            count = f"SELECT count(*) FROM {table}"  # noqa: S608
            with tenant_transaction(connection, Scope(db.org_b)):
                assert connection.execute(count).fetchone() == (0,), table
            with tenant_transaction(connection, Scope(db.org)):
                assert connection.execute(count).fetchone() == (1,), table
        for statement, params in (
            (VALUE, (db.org, "project", uuid4(), 0, "{}")),
            (SEARCH, (db.org, field, document, "y", None, None, None)),
        ):
            with (
                pytest.raises(InsufficientPrivilege),
                tenant_transaction(connection, Scope(db.org_b)),
            ):
                connection.execute(statement, params)
    finally:
        connection.execute("RESET ROLE")
        connection.execute(sql.SQL("DROP OWNED BY {}").format(role))
        connection.execute(sql.SQL("DROP ROLE {}").format(role))
