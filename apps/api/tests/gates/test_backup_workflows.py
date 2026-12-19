"""E19-S05: the backup and drill workflows keep their security-relevant shape.

Read as text (the API project has no YAML parser); each assertion is plant-verified.
"""

from __future__ import annotations

import re
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[4] / ".github" / "workflows"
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
