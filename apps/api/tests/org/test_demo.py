"""The demo tenant (E18-S09): marked, synthetic, reconciled, created once (TEN-011, PRIV-004)."""

import hashlib
import subprocess
import sys
from datetime import UTC, datetime
from decimal import Decimal
from uuid import uuid4

import psycopg
import pytest

from flo.api import demo
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.multipart import MultipartUpload
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.collaboration.service import CollaborationService
from flo.modules.org import demo_data as data
from flo.modules.org.mau import mau_for_org, mau_report
from flo.modules.org.schemas import MasterCreate, OrgUnitCreate
from flo.modules.org.service import OrgService
from flo.modules.projects.schemas import ProjectCreate
from flo.modules.projects.service import ProjectService
from flo.modules.sourcing.lifecycle import RfqLifecycle
from flo.modules.vendors.schemas import VendorCreate
from flo.modules.vendors.service import VendorService
from tests.org.test_bootstrap import admin_id, connection_url, create, settings
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db  # noqa: F401

PASSWORD = "disposable bootstrap test passphrase"
SENTINEL = "SENTINEL-zz"


class MemoryStorage:
    def __init__(self):
        self.objects = {}

    def put(self, key, data, *, content_type):
        self.objects[key] = data

    def get(self, key):
        return self.objects[key]

    def delete(self, key):
        del self.objects[key]


def run(conn, code="DEMO"):
    return demo.seed(conn, settings(conn), MemoryStorage(), password=PASSWORD, org_code=code)


def rows(conn, sql, params=()):
    with conn.transaction():
        return conn.execute(sql, params).fetchall()


def sentinel_tenant(conn):
    """Another real tenant whose names must never surface in the demo tenant (PRIV-004)."""
    create(conn, "OTHER", f"{SENTINEL.lower()}@example.test")
    org = rows(conn, "SELECT org_id FROM organization_code WHERE code='OTHER'")[0][0]
    scope, who = Scope(org), admin_id(conn, f"{SENTINEL.lower()}@example.test")
    units = OrgService(conn, scope, who)
    unit = units.create_unit(OrgUnitCreate(code="SENT", name=SENTINEL, kind="bu"))
    for kind, attributes in (("department", {}), ("ledger_account", {"account_type": "expense"})):
        units.create_master(
            kind,
            MasterCreate(
                code="ZZ", name=SENTINEL, attributes=attributes, effective_from=demo.START
            ),
        )
    VendorService(conn, scope, who, settings(conn)).create(
        VendorCreate(trading_name=SENTINEL, legal_name=SENTINEL, availability="global")
    )
    ProjectService(conn, scope, who, settings(conn)).create(
        ProjectCreate(
            bu_id=unit.id,
            name=SENTINEL,
            department_code="ZZ",
            ledger_account_code="ZZ",
            currency="USD",
        )
    )
    return org


def counts(conn, org):
    tables = (
        "org_unit",
        "vendor",
        "project",
        "requisition",
        "rfq",
        "bid",
        "purchase_order",
        "fixed_asset",
        "identity_membership",
        "audit_log",
        "ledger_entry",
    )
    with tenant_transaction(conn, Scope(org)):
        return {
            t: conn.execute(f"SELECT count(*) FROM {t} WHERE org_id=%s", (org,)).fetchone()[0]
            for t in tables
        }


def scoped(conn, org, sql):
    with tenant_transaction(conn, Scope(org)):
        return conn.execute(sql, {"org": org}).fetchall()


def test_the_demo_tenant(bootstrap_db, monkeypatch):
    conn = bootstrap_db
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))  # the CLI always has one
    other = sentinel_tenant(conn)
    org = run(conn)["org_id"]

    # the marker (P1), and only on the demo tenant
    assert rows(conn, "SELECT code,is_demo FROM organization_code ORDER BY code") == [
        ("DEMO", True),
        ("OTHER", False),
    ]

    def group(sql):
        return dict(scoped(conn, org, sql))

    # P5 floor
    assert counts(conn, org)["org_unit"] == 2 and counts(conn, org)["fixed_asset"] == 2
    assert counts(conn, org)["identity_membership"] == 7
    assert group(
        "SELECT kind,count(*) FROM master_record WHERE org_id=%(org)s "
        "GROUP BY kind HAVING kind IN ('department','ledger_account','uom','payment_term')"
    ) == {"department": 3, "ledger_account": 4, "uom": 8, "payment_term": 4}
    assert group("SELECT status::text,count(*) FROM vendor WHERE org_id=%(org)s GROUP BY 1") == {
        "active": 4,
        "pending_approval": 1,
        "suspended": 1,
    }
    assert group(
        "SELECT status::text,count(*) FROM requisition WHERE org_id=%(org)s GROUP BY 1"
    ) == {
        "draft": 3,  # R1, R2 and the returned R7
        "approval_pending": 2,
        "sourcing_in_progress": 1,
        "open_for_purchase": 1,  # R5: awarded, then partly ordered
        "rejected": 1,
    }
    assert (
        scoped(
            conn,
            org,
            "SELECT count(*) FROM requisition_line WHERE org_id=%(org)s "
            "AND catalogue_item_id IS NOT NULL",
        )[0][0]
        >= 3
    )
    assert group("SELECT status::text,count(*) FROM rfq WHERE org_id=%(org)s GROUP BY 1") == {
        "published": 1,
        "awarded": 1,
    }
    assert counts(conn, org)["bid"] == 3
    assert group(
        "SELECT status::text,count(*) FROM purchase_order WHERE org_id=%(org)s GROUP BY 1"
    ) == {"draft": 1, "approved": 1, "issued": 1}
    assert counts(conn, org)["project"] == 7  # five seeded, two generated by R5 and R6
    assert scoped(
        conn,
        org,
        "SELECT count(*) FROM workflow_version v WHERE v.org_id=%(org)s AND v.status='published'",
    ) == [(5,)]
    audited = scoped(
        conn, org, "SELECT after FROM audit_log WHERE org_id=%(org)s AND action='org.demo_seeded'"
    )
    assert audited == [({"code": "DEMO", "projects": 5, "requisitions": 8, "purchase_orders": 3},)]

    # money (P6)
    assert scoped(
        conn,
        org,
        "SELECT status FROM reconcile_run WHERE org_id=%(org)s",
    ) == [("ok",)]
    assert scoped(conn, org, "SELECT count(*) FROM balance_drift_report WHERE org_id=%(org)s") == [
        (0,)
    ]
    available = scoped(
        conn,
        org,
        "SELECT allocated-reserved-committed-actual FROM project_balance WHERE org_id=%(org)s",
    )
    assert available and all(value >= 0 for (value,) in available)
    for table, columns in (
        ("requisition_line", ("quantity", "unit_price", "amount")),
        ("bid_line", ("unit_price",)),
        ("po_line", ("quantity", "unit_price", "price")),
    ):
        for column in columns:
            values = scoped(conn, org, f"SELECT {column} FROM {table} WHERE org_id=%(org)s")
            assert values, table
            assert all(
                isinstance(v, Decimal) and v > 0 and v.as_tuple().exponent == -4 for (v,) in values
            ), (table, column, values)
    assert scoped(conn, org, "SELECT DISTINCT currency FROM ledger_entry WHERE org_id=%(org)s") == [
        ("USD",)
    ]

    # synthetic (PRIV-004)
    emails_ = scoped(
        conn,
        org,
        "SELECT i.email FROM identity i JOIN identity_membership m ON m.identity_id=i.id "
        "WHERE m.org_id=%(org)s UNION ALL SELECT email FROM vendor_contact "
        "WHERE org_id=%(org)s UNION ALL SELECT payload->>'to' FROM outbox "
        "WHERE org_id=%(org)s AND topic='email' AND payload ? 'to'",
    )
    assert emails_ and all(e.endswith("@example.com") for (e,) in emails_), emails_
    for table, column in (
        ("vendor", "trading_name"),
        ("project", "name"),
        ("org_unit", "name"),
        ("master_record", "name"),
    ):
        found = scoped(conn, org, f"SELECT {column} FROM {table} WHERE org_id=%(org)s")
        assert all(SENTINEL not in value for (value,) in found), (table, found)
    assert counts(conn, other)["vendor"] == 1  # the other tenant is untouched

    # the seed never emails a vendor, and its one shortcut in time is audited
    assert scoped(
        conn,
        org,
        "SELECT count(*) FROM outbox WHERE org_id=%(org)s AND topic='email' "
        "AND state IN ('pending', 'failed') AND payload->>'to' LIKE 'vendor%%'",
    ) == [(0,)]
    assert scoped(conn, org, "SELECT count(*) FROM rfq_invitee_version WHERE org_id=%(org)s") == [
        (0,)
    ]
    assert scoped(
        conn,
        org,
        "SELECT count(*) FROM audit_log WHERE org_id=%(org)s AND action='rfq.end_bidding'",
    ) == [(1,)]

    # a second run changes nothing
    before = counts(conn, org)
    with pytest.raises(demo.AlreadySeeded):
        run(conn)
    with pytest.raises(demo.AlreadySeeded):
        run(conn, "demo")
    assert counts(conn, org) == before


def test_the_seed_shortcuts_are_refused_outside_a_demo_tenant(bootstrap_db):
    conn = bootstrap_db
    org = create(conn, "REAL", "admin@example.test").org_id
    scope, who = Scope(org), admin_id(conn, "admin@example.test")
    rfqs = RfqLifecycle(conn, scope, who, settings(conn))
    files = CollaborationService(conn, scope, who, MemoryStorage())
    upload = MultipartUpload("q.txt", "text/plain", b"q", hashlib.sha256(b"q").hexdigest(), {})
    for shortcut in (
        lambda: rfqs.end_bidding(uuid4()),
        lambda: rfqs.publish(uuid4(), notify=False),
        lambda: files.store_demo_evidence("bid", uuid4(), upload),
    ):
        with pytest.raises(ProblemError) as refused:
            shortcut()
        assert refused.value.code == ErrorCode.FORBIDDEN


@pytest.mark.parametrize("args,code", [(["--help"], 0), ([], 2)])
def test_the_contracted_operator_command_runs(args, code):
    done = subprocess.run(
        [sys.executable, "-m", "flo.modules.org.demo", *args], capture_output=True, text=True
    )
    assert done.returncode == code, done.stderr
    assert "create" in done.stdout + done.stderr


def cli(monkeypatch, conn, password=PASSWORD, args=("create",)):
    monkeypatch.setenv("DATABASE_URL", connection_url(conn))
    monkeypatch.setenv("FLO_DEMO_PASSWORD", password)
    monkeypatch.setattr(demo, "Settings", lambda: settings(conn))
    monkeypatch.setattr(demo, "create_storage", lambda _: MemoryStorage())
    return demo.main(list(args))


def clean(out):
    text = out.out + out.err
    assert PASSWORD not in text
    for word in ("SELECT", "INSERT", "127.0.0.1", "localhost", "/Users", "Traceback"):
        assert word not in text, word


def test_cli_exit_codes(bootstrap_db, monkeypatch, capsys):
    conn = bootstrap_db
    assert cli(monkeypatch, conn, args=()) == 2  # bad arguments
    capsys.readouterr()
    assert cli(monkeypatch, conn, args=("create", "--org-code", "1bad")) == 2
    clean(capsys.readouterr())
    assert cli(monkeypatch, conn, password="short") == 2  # nothing is written
    clean(capsys.readouterr())
    assert rows(conn, "SELECT count(*) FROM organization_code") == [(0,)]

    create(conn, "DEMO", "someone@example.test")
    assert cli(monkeypatch, conn) == 3
    captured = capsys.readouterr()
    assert "already exists" in captured.err
    clean(captured)
    assert rows(conn, "SELECT is_demo FROM organization_code") == [(False,)]

    def boom(*_args, **_kwargs):
        raise psycopg.OperationalError("SELECT secret FROM /Users/x host=127.0.0.1")

    monkeypatch.setattr(demo, "seed", boom)
    assert cli(monkeypatch, conn) == 1
    captured = capsys.readouterr()
    assert captured.err == "Demo creation failed.\n"
    clean(captured)


def test_a_full_run_prints_the_sign_in_and_no_secret(bootstrap_db, monkeypatch, capsys):
    assert cli(monkeypatch, bootstrap_db, args=("create", "--org-code", "Second")) == 0
    captured = capsys.readouterr()
    assert "demo.admin.second@example.com" in captured.out and "Organization:" in captured.out
    clean(captured)


def test_the_seed_names_one_demo_prefix_per_code():
    assert demo.emails("DEMO")["admin"] == "demo.admin@example.com"
    assert set(demo.emails("DEMO")) == {"admin", *(key for key, _, _ in data.PEOPLE)}


def test_demo_users_count_in_neither_mau_row_nor_total(bootstrap_db):
    conn = bootstrap_db
    real = create(conn, "REAL", "real@example.test").org_id
    fake = create(conn, "DEMO", "fake@example.test", is_demo=True).org_id
    now = datetime(2026, 12, 11, 12, tzinfo=UTC)
    for org, email in ((real, "real@example.test"), (fake, "fake@example.test")):
        conn.execute(
            "INSERT INTO mau_day VALUES (%s, %s, %s)", (org, admin_id(conn, email), now.date())
        )
    report = mau_report(conn, now=now)
    assert report.total == 1 and [t.code for t in report.tenants] == ["REAL"]
    assert mau_for_org(conn, fake, now=now) == 0
