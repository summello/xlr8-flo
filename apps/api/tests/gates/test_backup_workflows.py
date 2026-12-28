"""E19-S05: the backup and drill workflows keep their security-relevant shape.

Read as text (the API project has no YAML parser); each assertion is plant-verified.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest

from flo.modules.ops.retention_map import KEPT_ATTACHMENTS
from tests.test_restore_drill import add_attachment, restored  # noqa: F401

ROOT = Path(__file__).resolve().parents[4]
WORKFLOWS = ROOT / ".github" / "workflows"
KEYS_SQL = (ROOT / "apps" / "api" / "scripts" / "backup_keys.sql").read_text()
BACKUP = (WORKFLOWS / "backup.yml").read_text()
DRILL = (WORKFLOWS / "restore-drill.yml").read_text()


def test_schedules() -> None:
    assert 'cron: "15 0 * * *"' in BACKUP
    assert 'cron: "0 3 1 * *"' in DRILL


def test_dump_is_piped_into_age_with_no_plaintext_redirect() -> None:
    assert re.search(
        r"pg_dump -Fc --no-owner --no-acl \S+ \| age -r \"\$BACKUP_AGE_RECIPIENT\"", BACKUP
    )


def test_direct_url_strips_pooler_and_fails_when_unchanged() -> None:
    assert "-pooler" in BACKUP and "s#(@[^/:?]*)-pooler#" in BACKUP
    assert re.search(r'\[ "\$direct" = "\$DATABASE_URL" \]', BACKUP) and "exit 1" in BACKUP


def test_no_workflow_touches_the_app_r2_secrets() -> None:
    for text in (BACKUP, DRILL):
        assert "flo-r2-access-key-id" not in text
        assert "flo-r2-secret-access-key" not in text
        assert "flo-r2-backup-access-key-id" in text


def test_age_identity_is_only_in_the_drill() -> None:
    assert "BACKUP_AGE_IDENTITY" not in BACKUP
    assert "BACKUP_AGE_IDENTITY" in DRILL


def test_lifecycle_rules_are_verified_each_night() -> None:
    assert "get-bucket-lifecycle-configuration" in BACKUP
    assert 'db/daily/" and .d == 30' in BACKUP and 'db/monthly/" and .d == 365' in BACKUP


def test_the_postgres_tools_match_the_production_major() -> None:
    # Production is Postgres 18 (Neon), and pg_dump refuses a server newer than itself.
    for text in (BACKUP, DRILL):
        assert set(re.findall(r"postgresql-client-(\d+)", text)) == {"18"}
    assert re.findall(r"library/postgres:(\d+)", DRILL) == ["18"]


def test_no_shell_tracing() -> None:
    for text in (BACKUP, DRILL):
        assert not re.search(r"set -\w*x|set -o xtrace", text)


def test_the_drill_pushes_only_the_evidence_branch() -> None:
    pushes = re.findall(r"^\s*git push.*$", DRILL, re.M)
    assert pushes == ["          git push origin ops/restore-drills"]
    assert "main" not in " ".join(pushes)


def test_the_identity_is_scoped_to_the_decrypt_step_only() -> None:
    steps = DRILL.split("\n      - ")
    holders = [s for s in steps if "BACKUP_AGE_IDENTITY" in s]
    assert len(holders) == 1 and holders[0].startswith("name: Decrypt and restore")
    assert "env:\n          # Only this step" in holders[0]


def test_the_drill_installs_from_the_lockfile() -> None:
    assert "uv sync --frozen" in DRILL and "pip install -e" not in DRILL
    assert "uv run --frozen" in DRILL


def test_r2_credentials_never_come_from_the_env_expression_context() -> None:
    # env.* set through GITHUB_ENV is not visible to ${{ env.* }} at step scope: it resolves empty.
    assert not re.search(r"\$\{\{\s*env\.(AWS|RCLONE)", BACKUP)
    assert "RCLONE_CONFIG_R2_ACCESS_KEY_ID=$value" in BACKUP


def test_the_dump_is_hashed_and_counted_from_the_uploaded_stream() -> None:
    assert "| tee fifos/sha fifos/size" in BACKUP and 'aws s3 cp - "s3://flo-backups/' in BACKUP
    assert "flo.dump.age >" not in BACKUP and "> flo.dump.age" not in BACKUP


# E18-S11: backups copy only the keys the database lists, with their own read-only login.


def database_secret_problems(workflow: str) -> list[str]:
    problems = []
    if "DATABASE_URL:flo-backup-database-url " not in workflow:
        problems.append("does not read flo-backup-database-url")
    if "flo-database-url" in workflow:
        problems.append("reads the application's database url")
    return problems


def test_the_backup_has_its_own_database_secret() -> None:
    assert database_secret_problems(BACKUP) == []
    old = BACKUP.replace("flo-backup-database-url", "flo-database-url")
    assert len(database_secret_problems(old)) == 2


def mirror_problems(workflow: str) -> list[str]:
    step = workflow.split("name: Mirror attachments and import files (never exports)", 1)
    if len(step) != 2:
        return ["mirror step missing"]
    body = step[1].split("\n      - ")[0]
    problems = []
    copies = [line for line in body.splitlines() if "rclone copy " in line]
    if not copies or any('--files-from-raw "$RUNNER_TEMP/keys.txt"' not in c for c in copies):
        problems.append("copy is not limited to the listed keys")
    guard = re.search(
        r'if \[ ! -s "\$RUNNER_TEMP/keys\.txt" \]; then\n\s+echo [^\n]+\n\s+else\n\s+rclone copy',
        body,
    )
    if guard is None:
        problems.append("an empty list does not skip the copy")
    if "-qAtX -v ON_ERROR_STOP=1 -f apps/api/scripts/backup_keys.sql" not in body:
        problems.append("the key list does not stop on error")
    return problems


def test_only_listed_keys_are_copied_and_an_empty_list_copies_nothing() -> None:
    assert mirror_problems(BACKUP) == []
    whole = BACKUP.replace('--files-from-raw "$RUNNER_TEMP/keys.txt" ', "")
    assert mirror_problems(whole) == ["copy is not limited to the listed keys"]
    unguarded = BACKUP.replace('if [ ! -s "$RUNNER_TEMP/keys.txt" ]; then', "if false; then")
    assert mirror_problems(unguarded) == ["an empty list does not skip the copy"]


RULES = {"db/daily/": 30, "db/monthly/": 365, "attachments/": 365}


def lifecycle_accepts(workflow: str, rules: dict[str, int]) -> bool:
    expression = re.search(r"jq -e '(.*?)' lifecycle\.json", workflow, re.S)
    assert expression is not None
    jq = shutil.which("jq")
    if jq is None:  # no jq here: hold the clause as text
        return all(f'.p == "{p}" and .d == {d}' in expression[1] for p, d in rules.items())
    document = {
        "Rules": [
            {"Status": "Enabled", "Filter": {"Prefix": p}, "Expiration": {"Days": d}}
            for p, d in rules.items()
        ]
    }
    run = subprocess.run(  # noqa: S603
        [jq, "-e", expression[1]], input=json.dumps(document), capture_output=True, text=True
    )
    return run.returncode == 0


def test_the_nightly_check_requires_the_attachments_rule() -> None:
    assert lifecycle_accepts(BACKUP, RULES)
    assert not lifecycle_accepts(BACKUP, {k: v for k, v in RULES.items() if k != "attachments/"})
    if shutil.which("jq"):
        assert not lifecycle_accepts(BACKUP, RULES | {"attachments/": 30})
    # planted: without the clause a missing rule passes (only jq can tell; else text differs)
    removed = re.sub(r"\n\s+and \(map\(select\(\.p == \"attachments/\"[^\n]*?== 1\)", "", BACKUP)
    assert removed != BACKUP
    without = {k: v for k, v in RULES.items() if k != "attachments/"}
    if shutil.which("jq"):
        assert lifecycle_accepts(removed, without)


def kept_in_sql(sql: str) -> set[str]:
    found = re.search(r"document_type NOT IN \(([^)]*)\)", sql)
    assert found is not None
    return set(re.findall(r"'([^']+)'", found[1]))


def test_the_sql_keeps_the_same_document_types_as_the_retention_map() -> None:
    assert kept_in_sql(KEYS_SQL) == set(KEPT_ATTACHMENTS)
    assert kept_in_sql(KEYS_SQL.replace("'bid', ", "")) != set(KEPT_ATTACHMENTS)


def listed(conn: psycopg.Connection) -> list[str]:
    cursor = conn.execute(KEYS_SQL)
    while cursor.nextset():
        pass
    return [row[0] for row in cursor.fetchall()]


def seed_keys(conn: psycopg.Connection, org_a, org_b) -> tuple[set[str], set[str]]:
    """(keys the backup must list, keys it must not). TENANTA is then deleted."""
    kept = add_attachment(conn, org_a, "purchase_order", f"{org_a}/po")
    user = conn.execute("SELECT id FROM identity LIMIT 1").fetchone()[0]
    batches, exports = set(), {"report-key", "part-key"}
    for org in (org_a, org_b):
        conn.execute("SELECT set_config('app.org_id', %s, false)", (str(org),))
        batch = uuid4()
        conn.execute(
            "INSERT INTO import_batch (id, org_id, template, template_version, uploader_id, "
            "file_sha256) VALUES (%s, %s, 't', 1, %s, %s)",
            (batch, org, user, "a" * 64),
        )
        batches.add(str(batch))
    conn.execute(
        "INSERT INTO report_export (org_id, id, requester_id, target_kind, format, request, "
        "status, storage_key) VALUES (%s, %s, %s, 'organization', 'pdf', '{}', 'done', "
        "'report-key')",
        (org_b, uuid4(), user),
    )
    export = uuid4()
    conn.execute(
        "INSERT INTO tenant_export (org_id, id, requester_id, status) VALUES (%s, %s, %s, 'done')",
        (org_b, export, user),
    )
    conn.execute(
        "INSERT INTO tenant_export_part (org_id, export_id, n, file_name, storage_key, "
        "size_bytes, sha256) VALUES (%s, %s, 1, 'data-1.zip', 'part-key', 3, %s)",
        (org_b, export, "a" * 64),
    )
    conn.execute("RESET app.org_id")
    conn.execute(
        "INSERT INTO tenant_deletion (org_id, code, deleted_at, retain_until, certificate, "
        "certificate_sha256) VALUES (%s, 'TENANTA', now(), now(), '{}', 'x')",
        (org_a,),
    )
    wanted = batches | {kept, f"{org_b}/1"}
    return wanted, exports | {f"{org_a}/1", f"{org_a}/2"}


def test_the_key_list_has_attachments_and_imports_and_no_export(restored) -> None:  # noqa: F811
    _url, conn, (org_a, _), (org_b, _) = restored
    wanted, unwanted = seed_keys(conn, org_a, org_b)
    keys = listed(conn)
    assert set(keys) == wanted and not set(keys) & unwanted
    assert keys == sorted(keys)


def setup_grants(role: str, database: str) -> str:
    """The exact statements the operator runs, from infra/SETUP.md."""
    guide = (ROOT / "infra" / "SETUP.md").read_text()
    block = re.search(r"```sql\n(\s*CREATE ROLE flo_backup .*?)```", guide, re.S)
    assert block is not None
    return (
        block[1]
        .replace("flo_backup", role)
        .replace("<database>", f'"{database}"')
        .replace("'...'", f"'{'A' * 43}'")
    )


def test_the_backup_login_reads_every_tenant_and_writes_nothing(restored) -> None:  # noqa: F811
    _url, conn, (org_a, _), (org_b, _) = restored
    wanted, _ = seed_keys(conn, org_a, org_b)
    suffix = uuid4().hex[:8]
    reader, blind = f"flo_backup_{suffix}", f"flo_blind_{suffix}"
    try:
        conn.execute(setup_grants(reader, conn.info.dbname))
        conn.execute(setup_grants(blind, conn.info.dbname).replace(" BYPASSRLS", ""))
        conn.execute(f"SET ROLE {blind}")
        with pytest.raises(psycopg.errors.InsufficientPrivilege, match="row-level security"):
            listed(conn)
        conn.execute("RESET ROLE")
        conn.execute("RESET row_security")
        conn.execute(f"SET ROLE {reader}")
        assert set(listed(conn)) == wanted
        for write in (
            "INSERT INTO import_batch SELECT * FROM import_batch",
            "UPDATE import_batch SET file_name = 'x'",
            "DELETE FROM import_batch",
        ):
            with pytest.raises(psycopg.errors.InsufficientPrivilege, match="permission denied"):
                conn.execute(write)
    finally:
        conn.execute("RESET ROLE")
        for role in (reader, blind):
            if conn.execute("SELECT 1 FROM pg_roles WHERE rolname = %s", (role,)).fetchone():
                conn.execute(f"DROP OWNED BY {role}")
                conn.execute(f"DROP ROLE {role}")


def test_no_run_can_overwrite_or_remove_another_runs_dump() -> None:
    """E18-S14 P4: latest.json still names a whole object after a second run that day fails."""
    [key] = re.findall(r'^\s*key="([^"]+)"$', BACKUP, re.M)
    assert key.startswith("db/daily/${day}/")  # the 30-day rule
    assert "${GITHUB_RUN_ID}" in key and "${GITHUB_RUN_ATTEMPT}" in key
    assert BACKUP.count("aws s3 rm") == 1 and 'aws s3 rm "s3://flo-backups/${key}"' in BACKUP


def size_step(workflow: str) -> str:
    """The shell of the step that adds up both buckets."""
    found = re.search(
        r"- name: Check that both buckets stay under 80%.*?run: \|\n(.*?)(?:\n\n|\n?\Z)",
        workflow,
        re.S,
    )
    assert found is not None
    return re.sub(r"^ {10}", "", found[1], flags=re.M)


def run_size_step(tmp_path: Path, workflow: str, backups: list[int], files: list[int]) -> int:
    if shutil.which("jq") is None:
        pytest.skip("needs jq")
    fake = tmp_path / "aws"
    # A bucket with nothing in it answers `null`, as the real command does.
    answers = {
        name: json.dumps(sizes or None)
        for name, sizes in (("flo-backups", backups), ("flo-attachments", files))
    }
    cases = "".join(f"*\" {name} \"*) echo '{body}';;\n" for name, body in answers.items())
    fake.write_text(f'#!/bin/sh\ncase " $* " in\n{cases}*) exit 9;;\nesac\n')
    fake.chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "R2_ENDPOINT_URL": "https://r2.test"}
    return subprocess.run(  # noqa: S603
        ["bash", "-c", size_step(workflow)],  # noqa: S607
        env=env,
        capture_output=True,
    ).returncode


def test_the_run_fails_at_80_percent_of_the_free_storage(tmp_path: Path) -> None:
    gb = 1_000_000_000
    assert run_size_step(tmp_path, BACKUP, [8 * gb], []) == 1  # backups alone
    assert run_size_step(tmp_path, BACKUP, [5 * gb, gb], [2 * gb]) == 1
    assert run_size_step(tmp_path, BACKUP, [5 * gb, gb], [2 * gb - 1]) == 0
    assert run_size_step(tmp_path, BACKUP, [], []) == 0
    planted = BACKUP.replace(
        "for bucket in flo-backups flo-attachments", "for bucket in flo-attachments"
    )
    assert run_size_step(tmp_path, planted, [8 * gb], []) == 0


def test_the_size_check_is_the_last_step_so_its_failure_skips_nothing() -> None:
    steps = re.findall(r"^ +- name: (.+)$", BACKUP, re.M)
    assert steps[-1].startswith("Check that both buckets")
    assert steps[-2].startswith("Verify the retention rules")
