"""E19-S05: the restore drill's check and verify, against a fully migrated throwaway database."""

from __future__ import annotations

import hashlib
import importlib.util
import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = importlib.util.spec_from_file_location(
    "restore_drill", ROOT / "apps" / "api" / "scripts" / "restore_drill.py"
)
assert SPEC is not None and SPEC.loader is not None
drill = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(drill)


def seed_tenant(conn, code, *, member, versions=0):
    org, bu, user, project = (uuid4() for _ in range(4))
    conn.execute("INSERT INTO organization(id,name) VALUES (%s,%s)", (org, code))
    conn.execute(
        "INSERT INTO identity(id,email,password_hash) VALUES (%s,%s,'$argon2id$x')",
        (user, f"{code.lower()}@example.test"),
    )
    conn.execute(
        "INSERT INTO organization_code(code,org_id,display_name) VALUES (%s,%s,%s)",
        (code, org, code),
    )
    conn.execute("SELECT set_config('app.org_id', %s, false)", (str(org),))
    if member:
        conn.execute(
            "INSERT INTO identity_membership(identity_id,org_id) VALUES (%s,%s)", (user, org)
        )
    conn.execute(
        "INSERT INTO org_unit(id,org_id,code,name,kind) VALUES (%s,%s,'BU','BU','bu')",
        (bu, org),
    )
    conn.execute(
        "INSERT INTO project(id,org_id,bu_id,number,name,owner_id,department_code,"
        "ledger_account_code,currency,created_by) VALUES (%s,%s,%s,'P1','P',%s,'D','L','USD',%s)",
        (project, org, bu, user, user),
    )
    # A project row may already carry a zero balance from the service; here it is raw SQL.
    conn.execute(
        "INSERT INTO ledger_entry(org_id,bu_id,project_id,entry_type,bucket,amount,currency,"
        "source_type,department_code,ledger_account_code,effective_date,actor_id) "
        "VALUES (%s,%s,%s,'allocation','allocated',100,'USD','system','D','L',now(),%s)",
        (org, bu, project, user),
    )
    conn.execute(
        "INSERT INTO project_balance(project_id,org_id,bu_id,currency,allocated) "
        "VALUES (%s,%s,%s,'USD',100)",
        (project, org, bu),
    )
    attachment = uuid4()
    conn.execute(
        "INSERT INTO attachment(id,org_id,document_type,document_id,created_by) "
        "VALUES (%s,%s,'project',%s,%s)",
        (attachment, org, project, user),
    )
    for n in range(1, versions + 1):
        key = f"{org}/{n}"
        conn.execute(
            "INSERT INTO attachment_version(id,org_id,attachment_id,version,original_filename,"
            "display_name,storage_key,media_type,size_bytes,sha256,scan_status,uploaded_by) "
            "VALUES (%s,%s,%s,%s,'f','f',%s,'text/plain',3,%s,'clean',%s)",
            (uuid4(), org, attachment, n, key, hashlib.sha256(b"abc").hexdigest(), user),
        )
    return org, project


@pytest.fixture
def restored(migrated_database):
    with psycopg.connect(migrated_database, autocommit=True) as conn:
        a = seed_tenant(conn, "TENANTA", member=True, versions=2)
        b = seed_tenant(conn, "TENANTB", member=False, versions=1)
        conn.execute("RESET app.org_id")
        yield migrated_database, conn, a, b


def run_check(url, tmp_path, sample=50):
    out = tmp_path / "sample.json"
    return drill.check(url, sample, out), out


def test_check_reconciles_both_tenants_and_samples_versions(restored, tmp_path, capsys):
    url, _conn, _a, _b = restored
    code, out = run_check(url, tmp_path)
    assert code == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["organizations"] == 2 and summary["drift_rows"] == 0
    assert summary["project"] == 2 and summary["ledger_entry"] == 2
    sample = json.loads(out.read_text())
    assert len(sample) == 3 and set(sample[0]) == {"storage_key", "sha256", "size_bytes"}
    assert len(json.loads((run_check(url, tmp_path, sample=1)[1]).read_text())) == 1


def test_the_sample_skips_files_a_tenant_deletion_removed(restored, tmp_path):
    url, conn, (org_a, _), _b = restored
    kept = add_attachment(conn, org_a, "purchase_order", f"{org_a}/po")
    conn.execute(
        "INSERT INTO tenant_deletion (org_id, code, deleted_at, retain_until, certificate, "
        "certificate_sha256) VALUES (%s, 'TENANTA', now(), now(), '{}', 'x')",
        (org_a,),
    )
    sample = json.loads(run_check(url, tmp_path)[1].read_text())
    keys = {entry["storage_key"] for entry in sample}
    assert kept in keys and not keys & {f"{org_a}/1", f"{org_a}/2"}
    assert len(keys) == 2  # plus the other tenant's one version


def add_attachment(conn, org, document_type, key):
    attachment = uuid4()
    user = conn.execute("SELECT id FROM identity LIMIT 1").fetchone()[0]
    conn.execute("SELECT set_config('app.org_id', %s, false)", (str(org),))
    conn.execute(
        "INSERT INTO attachment(id,org_id,document_type,document_id,created_by) "
        "VALUES (%s,%s,%s,%s,%s)",
        (attachment, org, document_type, uuid4(), user),
    )
    conn.execute(
        "INSERT INTO attachment_version(id,org_id,attachment_id,version,original_filename,"
        "display_name,storage_key,media_type,size_bytes,sha256,scan_status,uploaded_by) "
        "VALUES (%s,%s,%s,1,'f','f',%s,'text/plain',3,%s,'clean',%s)",
        (uuid4(), org, attachment, key, hashlib.sha256(b"abc").hexdigest(), user),
    )
    conn.execute("RESET app.org_id")
    return key


def test_drift_in_the_tenant_without_a_membership_fails(restored, tmp_path):
    url, conn, _a, (org_b, project_b) = restored
    conn.execute("UPDATE project_balance SET allocated = 101 WHERE project_id = %s", (project_b,))
    assert run_check(url, tmp_path)[0] == 1


def test_an_altered_balance_fails(restored, tmp_path):
    url, conn, (org_a, project_a), _b = restored
    conn.execute("UPDATE project_balance SET reserved = 5 WHERE project_id = %s", (project_a,))
    assert run_check(url, tmp_path)[0] == 1


def sample_dir(tmp_path):
    (tmp_path / "objs" / "k").mkdir(parents=True)
    (tmp_path / "objs" / "k" / "a").write_bytes(b"abc")
    (tmp_path / "objs" / "k" / "b").write_bytes(b"abc")
    entry = {"sha256": hashlib.sha256(b"abc").hexdigest(), "size_bytes": 3}
    sample = tmp_path / "s.json"
    sample.write_text(json.dumps([{"storage_key": f"k/{n}", **entry} for n in "ab"]))
    return sample, tmp_path / "objs"


def test_verify_passes_when_every_file_matches(tmp_path):
    sample, objs = sample_dir(tmp_path)
    assert drill.verify(sample, objs) == 0


def test_verify_names_a_changed_file_without_its_content(tmp_path, capsys):
    sample, objs = sample_dir(tmp_path)
    (objs / "k" / "b").write_bytes(b"xyz")  # same size, different bytes
    assert drill.verify(sample, objs) == 1
    err = capsys.readouterr().err
    assert "k/b" in err and "xyz" not in err and "k/a" not in err


def test_verify_fails_on_a_missing_file(tmp_path, capsys):
    sample, objs = sample_dir(tmp_path)
    (objs / "k" / "a").unlink()
    assert drill.verify(sample, objs) == 1
    assert "k/a" in capsys.readouterr().err
