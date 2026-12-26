from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import textwrap
import tomllib
from collections.abc import Sequence
from importlib.machinery import SourceFileLoader
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[4]
FIXTURES = Path(__file__).parent / "fixtures"
FLO = ROOT / "agents" / "scripts" / "flo"


def run_gate(
    command: Sequence[str],
    *,
    cwd: Path,
    python_path: Path | None = None,
) -> subprocess.CompletedProcess[str]:
    environment = os.environ.copy()
    for variable in (
        "COVERAGE_PROCESS_START",
        "COV_CORE_CONFIG",
        "COV_CORE_DATAFILE",
        "COV_CORE_SOURCE",
    ):
        environment.pop(variable, None)
    if python_path is not None:
        environment["PYTHONPATH"] = str(python_path)
    return subprocess.run(
        command,
        cwd=cwd,
        check=False,
        capture_output=True,
        text=True,
        env=environment,
    )


def output(result: subprocess.CompletedProcess[str]) -> str:
    return result.stdout + result.stderr


def assert_rejects(result: subprocess.CompletedProcess[str], *names: str) -> None:
    assert result.returncode != 0, output(result)
    gate_output = output(result)
    for name in names:
        assert name in gate_output, gate_output


def assert_accepts(result: subprocess.CompletedProcess[str]) -> None:
    assert result.returncode == 0, output(result)


def workflow_step(source: str, name: str) -> str:
    marker = f"      - name: {name}"
    start = source.index(marker)
    end = source.find("\n      - name:", start + len(marker))
    return source[start:] if end == -1 else source[start:end]


def assert_release_workflow_policy(source: str) -> None:
    image_scan = workflow_step(source, "Scan built API image")
    assert "scan-type: image" in image_scan
    assert "severity: 'CRITICAL,HIGH'" in image_scan
    assert "exit-code: '1'" in image_scan
    assert "ignore-unfixed: true" in image_scan
    assert "limit-severities-for-sarif: true" in image_scan
    assert "format: sarif" in image_scan
    assert "continue-on-error" not in image_scan
    assert source.index("- name: Scan built API image") < source.index('docker push "$IMAGE_TAG"')
    assert source.index("- name: Generate deployed-image SBOM") < source.index(
        'docker push "$IMAGE_TAG"'
    )
    assert "category: trivy-dependency-scan" in source
    assert "category: trivy-container-image" in source
    assert source.index("gcloud run jobs execute flo-migrate") < source.index(
        "gcloud run deploy flo-api"
    )
    deploy = source[source.index("gcloud run deploy flo-api") :]
    assert '--image "${{ steps.push.outputs.digest }}"' in deploy
    assert "--source" not in deploy
    assert "credentials_json" not in source
    assert "workload_identity_provider: ${{ secrets.GCP_WIF_PROVIDER }}" in source
    assert f"grep -RIlE -- '{SPA_SECRET_MARKER}' apps/web/dist" in source
    assert 'grep -RIlF -- "$GCP_PROJECT" apps/web/dist' in source


def test_the_deploy_carries_the_signup_settings_with_the_api_defaults() -> None:
    """E18-S14 P5: --set-env-vars replaces every variable, so one set by hand would be lost."""
    source = (ROOT / ".github/workflows/ci.yml").read_text(encoding="utf-8")
    deploy = source[source.index("gcloud run deploy flo-api") :]
    config = (ROOT / "apps/api/src/flo/kernel/config.py").read_text(encoding="utf-8")
    assert "signup_enabled: bool = False\n" in config
    assert 'signup_terms_version: str = "2026-12-draft"\n' in config
    for name, default in (
        ("FLO_SIGNUP_ENABLED", "false"),
        ("FLO_SIGNUP_TERMS_VERSION", "2026-12-draft"),
    ):
        assert f"{name}: ${{{{ vars.{name} || '{default}' }}}}" in source
        assert f"{name}=${{{name}}}" in deploy


SPA_SECRET_MARKER = r"(^|[^A-Za-z0-9])sk-[A-Za-z0-9_-]{20,}|-----BEGIN"


@pytest.mark.parametrize(
    ("bundle", "flagged"),
    [
        ("fetch(`/api/v1/projects/${id}/risk-indicators`)", False),
        ("task-list-item-with-a-very-long-class-name-here", False),
        ('const key="sk-proj-abcdefghijklmnopqrstuvwx"', True),
        ("sk-abcdefghijklmnopqrstuvwxyz0123", True),
        ("-----BEGIN PRIVATE KEY-----", True),
    ],
)
def test_spa_secret_marker_flags_keys_and_not_words_containing_sk(
    tmp_path: Path, bundle: str, flagged: bool
) -> None:
    (tmp_path / "index.js").write_text(bundle, encoding="utf-8")
    result = subprocess.run(
        ["grep", "-RIlE", "--", SPA_SECRET_MARKER, str(tmp_path)],
        capture_output=True,
        text=True,
        check=False,
    )
    assert (result.returncode == 0) is flagged


def assert_migration_workflow_policy(source: str) -> None:
    build = workflow_step(source, "Build API image locally")
    verify = workflow_step(source, "Verify migration runner in API image")
    configure = workflow_step(
        source,
        "Configure and run migrations before serving the new revision",
    )
    assert 'docker build --file apps/api/Containerfile --tag "$IMAGE_TAG" .' in build
    assert '"$IMAGE_TAG" -m flo.kernel.migrate --check' in verify
    assert "Path('/app/migrations').glob('*.py')" in verify
    assert "gcloud run jobs describe flo-migrate" in configure
    assert "gcloud run jobs update flo-migrate" in configure
    assert "gcloud run jobs create flo-migrate" in configure
    assert configure.count("--command python") == 2
    assert configure.count("--args=-m,flo.kernel.migrate") == 2
    assert configure.count("--max-retries 0") == 2
    assert configure.count("--task-timeout 10m") == 2
    # E19-S12: migrations have their own login, the API never gets it, and neither falls back.
    assert configure.count("--set-secrets DATABASE_URL=flo-migrate-database-url:latest") == 2
    assert "flo-database-url" not in configure
    deploy = workflow_step(source, "Deploy API by immutable digest")
    assert "DATABASE_URL=flo-database-url:latest," in deploy
    assert "flo-migrate-database-url" not in deploy


def _deploy_condition(source: str) -> str:
    deploy = source.index("  deploy:\n")
    start = source.index("    if: |\n", deploy) + len("    if: |\n")
    end = source.index("    permissions:\n", start)
    return " ".join(line.strip() for line in source[start:end].splitlines())


def evaluate_deploy_condition(source: str, event_name: str, ref: str) -> bool:
    expected = (
        "always() && !failure() && !cancelled() "
        "&& needs.detect.outputs.api == 'true' "
        "&& ( (github.ref == 'refs/heads/main' && github.event_name == 'push') "
        "|| ( github.event_name == 'workflow_dispatch' "
        "&& ( github.ref == 'refs/heads/main' "
        "|| startsWith(github.ref, 'refs/heads/milestone/') ) ) )"
    )
    assert _deploy_condition(source) == expected
    return (event_name == "push" and ref == "refs/heads/main") or (
        event_name == "workflow_dispatch"
        and (ref == "refs/heads/main" or ref.startswith("refs/heads/milestone/"))
    )


def assert_registry_prune_policy(source: str) -> None:
    prune = workflow_step(
        source,
        "Prune registry to 3 images (Artifact Registry free tier is 0.5 GB)",
    )
    assert "python apps/api/scripts/prune_registry.py" in prune
    assert '--image "us-central1-docker.pkg.dev/${GCP_PROJECT}/flo/flo-api"' in prune
    assert '--current-image "${{ steps.push.outputs.digest }}"' in prune


def assert_single_origin_release_policy(
    workflow: str,
    production_environment: str,
    worker_configuration: str,
) -> None:
    environment = dict(
        line.partition("=")[::2]
        for line in production_environment.splitlines()
        if line and not line.startswith("#")
    )
    worker = tomllib.loads(worker_configuration)
    assert environment == {"VITE_API_BASE_URL": "/api"}
    assert "CLOUD_RUN_ORIGIN: ${{ vars.CLOUD_RUN_ORIGIN }}" in workflow
    assert "--ingress all" in workflow
    assert "ORIGIN_SHARED_SECRET=flo-origin-shared-secret:latest" in workflow
    assert 'grep -RIlF -- "$cloud_run_host" apps/web/dist' in workflow
    assert "https?://xlr8flo\\.summello\\.com/api" in workflow
    assert workflow.index("npx wrangler deploy") < workflow.index("npx wrangler pages deploy")
    assert worker["workers_dev"] is False
    assert worker["secrets"] == {"required": ["ORIGIN_SHARED_SECRET"]}
    assert worker["triggers"] == {"crons": ["*/15 * * * *"]}
    assert worker["routes"] == [
        {
            "pattern": pattern,
            "zone_name": "summello.com",
        }
        # E30-S14 P2: the API and exactly the two assistant discovery documents.
        for pattern in (
            "xlr8flo.summello.com/api/*",
            "xlr8flo.summello.com/.well-known/oauth-authorization-server",
            "xlr8flo.summello.com/.well-known/oauth-protected-resource/api/v1/mcp",
        )
    ]


def make_package(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)
    (path / "__init__.py").write_text("", encoding="utf-8")


def copy_import_linter_project(tmp_path: Path) -> Path:
    project = tmp_path / "repo"
    project.mkdir()
    shutil.copy2(ROOT / ".importlinter", project / ".importlinter")
    for package in (
        project / "flo",
        project / "flo" / "api",
        project / "flo" / "modules",
        project / "flo" / "modules" / "a",
        project / "flo" / "modules" / "b",
        *(
            project / "flo" / "modules" / name
            for name in (
                "budget",
                "requisitions",
                "purchasing",
                "sourcing",
                "approvals",
                "assets",
                "customfields",
                "vendors",
            )
        ),
        project / "flo" / "modules" / "reporting",
        project / "flo" / "kernel",
        project / "flo" / "kernel" / "db",
        project / "flo" / "kernel" / "identity",
    ):
        make_package(package)
    (project / "flo" / "modules" / "b" / "values.py").write_text("VALUE = 1\n", encoding="utf-8")
    (project / "flo" / "modules" / "vendors" / "schemas.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    (project / "flo" / "modules" / "b" / "__init__.py").write_text(
        "from .values import VALUE\n", encoding="utf-8"
    )
    (project / "flo" / "kernel" / "identity" / "local.py").write_text(
        "class LocalIdentityProvider: pass\n", encoding="utf-8"
    )
    (project / "flo" / "kernel" / "identity" / "__init__.py").write_text(
        "from flo.kernel.identity.local import LocalIdentityProvider\n",
        encoding="utf-8",
    )
    return project


def run_import_linter(project: Path) -> subprocess.CompletedProcess[str]:
    return run_gate(
        ["lint-imports", "--config", ".importlinter", "--no-cache"],
        cwd=project,
        python_path=project,
    )


def copy_tenancy_project(tmp_path: Path) -> Path:
    project = tmp_path / "repo"
    scripts = project / "apps" / "api" / "scripts"
    source = project / "apps" / "api" / "src"
    scripts.mkdir(parents=True)
    shutil.copy2(ROOT / "apps" / "api" / "scripts" / "check_tenancy.py", scripts)
    shutil.copytree(ROOT / "apps" / "api" / "src" / "flo", source / "flo")
    shutil.copytree(ROOT / "migrations", project / "migrations")
    return project


def run_tenancy(project: Path) -> subprocess.CompletedProcess[str]:
    return run_gate(
        [sys.executable, "apps/api/scripts/check_tenancy.py"],
        cwd=project,
        python_path=project / "apps" / "api" / "src",
    )


def copy_flo(tmp_path: Path) -> Path:
    project = tmp_path / "repo"
    destination = project / "agents" / "scripts" / "flo"
    destination.parent.mkdir(parents=True)
    shutil.copy2(FLO, destination)
    return project


def commit_repository(project: Path) -> None:
    assert_accepts(run_gate(["git", "init", "--quiet"], cwd=project))
    assert_accepts(run_gate(["git", "add", "."], cwd=project))
    assert_accepts(
        run_gate(
            [
                "git",
                "-c",
                "user.name=Gate Self-Test",
                "-c",
                "user.email=gate-self-test@example.invalid",
                "commit",
                "--quiet",
                "-m",
                "fixture",
            ],
            cwd=project,
        )
    )


def load_flo() -> ModuleType:
    loader = SourceFileLoader("flo_delivery_script", str(FLO))
    spec = importlib.util.spec_from_loader(loader.name, loader)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_money_float_ban_rejects_return_annotation_and_then_passes(tmp_path: Path) -> None:
    money_module = tmp_path / "modules" / "budget"
    money_module.mkdir(parents=True)
    violation = money_module / "amounts.py"
    shutil.copy2(FIXTURES / "money_float.py", violation)
    command = [
        sys.executable,
        str(ROOT / "apps" / "api" / "scripts" / "check_money_floats.py"),
        str(money_module),
    ]

    assert_rejects(run_gate(command, cwd=tmp_path), "amounts.py", "float is banned")
    violation.unlink()
    assert_accepts(run_gate(command, cwd=tmp_path))


def test_module_boundary_rejects_cross_module_import_and_then_passes(tmp_path: Path) -> None:
    project = copy_import_linter_project(tmp_path)
    violation = project / "flo" / "modules" / "a" / "violation.py"
    shutil.copy2(FIXTURES / "module_boundary.py", violation)

    assert_rejects(
        run_import_linter(project),
        "Business modules are independent",
        "flo.modules.a",
        "flo.modules.b",
        "BROKEN",
    )
    violation.unlink()
    assert_accepts(run_import_linter(project))


@pytest.mark.parametrize("module", ("assets", "customfields", "reporting"))
def test_vendors_schemas_import_is_rejected_outside_vendors_and_then_passes(
    tmp_path: Path, module: str
) -> None:
    project = copy_import_linter_project(tmp_path)
    violation = project / "flo" / "modules" / module / "violation.py"
    violation.write_text("from flo.modules.vendors.schemas import VALUE\n", encoding="utf-8")

    assert_rejects(
        run_import_linter(project),
        "never import vendors.schemas",
        f"flo.modules.{module}",
    )
    violation.unlink()
    assert_accepts(run_import_linter(project))


def test_unit_price_rounding_outside_kernel_money_is_rejected(tmp_path: Path) -> None:
    """AGENTS 3.1: a raw 4-place quantize in modules/ bypasses kernel/money.quantize_unit_price."""
    pattern = re.compile(r"\.quantize\(\s*Decimal\(\"0\.0001\"")
    modules = ROOT / "apps" / "api" / "src" / "flo" / "modules"

    def offenders(root: Path) -> list[str]:
        return [str(p) for p in root.rglob("*.py") if pattern.search(p.read_text("utf-8"))]

    assert offenders(modules) == []
    planted = tmp_path / "planted.py"
    planted.write_text('x = y.quantize(Decimal("0.0001"))\n', encoding="utf-8")
    assert offenders(tmp_path) == [str(planted)]


@pytest.mark.parametrize(
    ("imported", "allowed"),
    (
        ("service", True),
        ("schemas", True),
        ("models", False),
        ("repo", False),
        ("db", False),
    ),
)
def test_module_boundary_allows_only_service_and_schemas(
    tmp_path: Path, imported: str, allowed: bool
) -> None:
    project = copy_import_linter_project(tmp_path)
    (project / "flo" / "modules" / "b" / f"{imported}.py").write_text(
        "VALUE = 1\n", encoding="utf-8"
    )
    (project / "flo" / "modules" / "a" / "caller.py").write_text(
        f"from flo.modules.b.{imported} import VALUE\n\nTOTAL = VALUE\n",
        encoding="utf-8",
    )
    result = run_import_linter(project)
    if allowed:
        assert_accepts(result)
    else:
        assert_rejects(
            result, "Business modules are independent", "flo.modules.a", f"flo.modules.b.{imported}"
        )


def test_module_boto3_import_fails_and_then_passes(tmp_path: Path) -> None:
    project = copy_import_linter_project(tmp_path)
    violation = project / "flo" / "modules" / "a" / "storage_violation.py"
    shutil.copy2(FIXTURES / "module_boto3.py", violation)

    assert_rejects(
        run_import_linter(project),
        "Business modules use kernel ports for external effects",
        "flo.modules.a",
        "boto3",
        "BROKEN",
    )
    violation.unlink()
    assert_accepts(run_import_linter(project))


@pytest.mark.parametrize(
    ("source_module", "violation_path"),
    [
        ("flo.api.violation", Path("flo/api/violation.py")),
        ("flo.modules.a.violation", Path("flo/modules/a/violation.py")),
        ("flo.kernel.db.violation", Path("flo/kernel/db/violation.py")),
    ],
    ids=("api", "module", "kernel-sibling"),
)
def test_identity_contract_rejects_adapter_import_and_then_passes(
    tmp_path: Path, source_module: str, violation_path: Path
) -> None:
    project = copy_import_linter_project(tmp_path)
    violation = project / violation_path
    shutil.copy2(FIXTURES / "identity_adapter.py", violation)

    assert_rejects(
        run_import_linter(project),
        "Local identity adapter is hidden behind the port",
        source_module,
        "flo.kernel.identity.local",
        "BROKEN",
    )
    violation.unlink()
    assert_accepts(run_import_linter(project))


def test_tenancy_rls_rejects_numeric_table_without_rls_and_then_passes(
    tmp_path: Path,
) -> None:
    project = copy_tenancy_project(tmp_path)
    violation = project / "migrations" / "9999_tenant_without_rls.py"
    shutil.copy2(FIXTURES / "tenant_without_rls.py", violation)

    assert_rejects(run_tenancy(project), "9999_tenant_without_rls.py", "tenant table t")
    violation.unlink()
    assert_accepts(run_tenancy(project))


def test_tenancy_policy_rejects_constant_predicate_and_then_passes(tmp_path: Path) -> None:
    project = copy_tenancy_project(tmp_path)
    violation = project / "migrations" / "9999_tenant_constant_policy.py"
    shutil.copy2(FIXTURES / "tenant_constant_policy.py", violation)

    assert_rejects(run_tenancy(project), "9999_tenant_constant_policy.py", "tenant table t")
    violation.unlink()
    assert_accepts(run_tenancy(project))


def test_tenancy_openapi_rejects_org_id_parameter_and_then_passes(tmp_path: Path) -> None:
    project = copy_tenancy_project(tmp_path)
    health = project / "apps" / "api" / "src" / "flo" / "api" / "health.py"
    clean_health = health.read_bytes()
    shutil.copy2(FIXTURES / "openapi_org_id.py", health)

    assert_rejects(run_tenancy(project), "OpenAPI operation accepts org_id", "GET /planted")
    health.write_bytes(clean_health)
    assert_accepts(run_tenancy(project))


def test_postgres_pooling_guard_rejects_missing_roots_and_session_set_then_passes(
    tmp_path: Path,
) -> None:
    source = tmp_path / "src"
    migrations = tmp_path / "migrations"
    command = [
        sys.executable,
        str(ROOT / "apps" / "api" / "scripts" / "check_postgres_pooling.py"),
        str(source),
        str(migrations),
    ]

    assert_rejects(run_gate(command, cwd=tmp_path), "MISSING", "pooling scan root")

    source.mkdir()
    migrations.mkdir()
    (source / "safe.py").write_text(
        "LOCAL = \"SET LOCAL app.org_id = 'safe'\"\n"
        'UPDATE = """UPDATE job\nSET state = \'done\'"""\n',
        encoding="utf-8",
    )
    violation = migrations / "planted.py"
    violation.write_text(
        "STATEMENT = \"SET app.org_id = 'leaks-across-clients'\"\n",
        encoding="utf-8",
    )

    assert_rejects(
        run_gate(command, cwd=tmp_path),
        "planted.py",
        "session-scoped SET is forbidden",
    )
    violation.unlink()
    assert_accepts(run_gate(command, cwd=tmp_path))


def test_deploy_resource_check_rejects_argon2_memory_drift_and_then_passes(
    tmp_path: Path,
) -> None:
    project = tmp_path / "repo"
    workflow = project / ".github" / "workflows" / "ci.yml"
    config = project / "apps" / "api" / "src" / "flo" / "kernel" / "config.py"
    script = project / "apps" / "api" / "scripts" / "check_deploy_resources.py"
    workflow.parent.mkdir(parents=True)
    config.parent.mkdir(parents=True)
    script.parent.mkdir(parents=True)
    shutil.copy2(ROOT / ".github" / "workflows" / "ci.yml", workflow)
    shutil.copy2(ROOT / "apps" / "api" / "src" / "flo" / "kernel" / "config.py", config)
    shutil.copy2(ROOT / "apps" / "api" / "scripts" / "check_deploy_resources.py", script)
    clean_config = config.read_bytes()
    config.write_text(
        config.read_text(encoding="utf-8").replace(
            "default=64 * 1024,",
            "default=256 * 1024,",
            1,
        ),
        encoding="utf-8",
    )
    command = [
        sys.executable,
        str(script),
        "--workflow",
        str(workflow),
        "--config",
        str(config),
    ]

    assert_rejects(run_gate(command, cwd=project), "Argon2 invariant", "require 1280 MiB")
    config.write_bytes(clean_config)
    assert_accepts(run_gate(command, cwd=project))


def test_deploy_resource_check_rejects_a_missing_runtime_service_account(
    tmp_path: Path,
) -> None:
    project = tmp_path / "repo"
    workflow = project / ".github" / "workflows" / "ci.yml"
    config = project / "apps" / "api" / "src" / "flo" / "kernel" / "config.py"
    script = project / "apps" / "api" / "scripts" / "check_deploy_resources.py"
    workflow.parent.mkdir(parents=True)
    config.parent.mkdir(parents=True)
    script.parent.mkdir(parents=True)
    shutil.copy2(ROOT / ".github" / "workflows" / "ci.yml", workflow)
    shutil.copy2(ROOT / "apps" / "api" / "src" / "flo" / "kernel" / "config.py", config)
    shutil.copy2(ROOT / "apps" / "api" / "scripts" / "check_deploy_resources.py", script)
    clean_workflow = workflow.read_bytes()
    source = workflow.read_text(encoding="utf-8")
    stripped = re.sub(
        (
            r"\n\s*--service-account [^\n]*\\"
            r"(?=\n\s*--set-secrets DATABASE_URL=flo-database-url:latest,ORIGIN_SHARED)"
        ),
        "",
        source,
        count=1,
    )
    assert stripped != source, "the deploy step must name a runtime service account"
    workflow.write_text(stripped, encoding="utf-8")
    command = [
        sys.executable,
        str(script),
        "--workflow",
        str(workflow),
        "--config",
        str(config),
    ]

    assert_rejects(run_gate(command, cwd=project), "--service-account is missing")
    workflow.write_bytes(clean_workflow)
    assert_accepts(run_gate(command, cwd=project))


def test_deploy_resource_check_rejects_a_missing_r2_secret_mapping_and_then_passes(
    tmp_path: Path,
) -> None:
    project = tmp_path / "repo"
    workflow = project / ".github" / "workflows" / "ci.yml"
    config = project / "apps" / "api" / "src" / "flo" / "kernel" / "config.py"
    script = project / "apps" / "api" / "scripts" / "check_deploy_resources.py"
    workflow.parent.mkdir(parents=True)
    config.parent.mkdir(parents=True)
    script.parent.mkdir(parents=True)
    shutil.copy2(ROOT / ".github" / "workflows" / "ci.yml", workflow)
    shutil.copy2(ROOT / "apps" / "api" / "src" / "flo" / "kernel" / "config.py", config)
    shutil.copy2(ROOT / "apps" / "api" / "scripts" / "check_deploy_resources.py", script)
    clean_workflow = workflow.read_bytes()
    source = workflow.read_text(encoding="utf-8")
    planted = source.replace(
        ",S3_ACCESS_KEY_ID=flo-r2-access-key-id:latest",
        "",
        1,
    )
    assert planted != source, "the deploy step must map the R2 access-key secret"
    workflow.write_text(planted, encoding="utf-8")
    command = [
        sys.executable,
        str(script),
        "--workflow",
        str(workflow),
        "--config",
        str(config),
    ]

    assert_rejects(
        run_gate(command, cwd=project),
        "MISSING",
        "S3_ACCESS_KEY_ID=flo-r2-access-key-id:latest",
    )
    workflow.write_bytes(clean_workflow)
    assert_accepts(run_gate(command, cwd=project))


def test_deploy_resource_check_rejects_a_missing_resend_secret_and_then_passes(
    tmp_path: Path,
) -> None:
    project = tmp_path / "repo"
    workflow = project / ".github" / "workflows" / "ci.yml"
    config = project / "apps" / "api" / "src" / "flo" / "kernel" / "config.py"
    script = project / "apps" / "api" / "scripts" / "check_deploy_resources.py"
    workflow.parent.mkdir(parents=True)
    config.parent.mkdir(parents=True)
    script.parent.mkdir(parents=True)
    shutil.copy2(ROOT / ".github" / "workflows" / "ci.yml", workflow)
    shutil.copy2(ROOT / "apps" / "api" / "src" / "flo" / "kernel" / "config.py", config)
    shutil.copy2(ROOT / "apps" / "api" / "scripts" / "check_deploy_resources.py", script)
    clean_workflow = workflow.read_bytes()
    source = workflow.read_text(encoding="utf-8")
    planted = source.replace(
        ",RESEND_API_KEY=flo-resend-api-key:latest",
        "",
        1,
    )
    assert planted != source, "the deploy step must map the Resend secret"
    workflow.write_text(planted, encoding="utf-8")
    command = [
        sys.executable,
        str(script),
        "--workflow",
        str(workflow),
        "--config",
        str(config),
    ]

    assert_rejects(
        run_gate(command, cwd=project),
        "MISSING",
        "RESEND_API_KEY=flo-resend-api-key:latest",
    )
    workflow.write_bytes(clean_workflow)
    assert_accepts(run_gate(command, cwd=project))


@pytest.mark.parametrize(
    "reference",
    [
        "RESEND_DOMAIN_API_KEY=flo-resend-domain-api-key:latest",
        "RESEND_WEBHOOK_SECRET=flo-resend-webhook-secret:latest",
    ],
)
def test_deploy_resource_check_rejects_a_missing_email_deliverability_secret(
    tmp_path: Path, reference: str
) -> None:
    project = tmp_path / "repo"
    workflow = project / ".github" / "workflows" / "ci.yml"
    config = project / "apps" / "api" / "src" / "flo" / "kernel" / "config.py"
    script = project / "apps" / "api" / "scripts" / "check_deploy_resources.py"
    for path in (workflow, config, script):
        path.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(ROOT / ".github" / "workflows" / "ci.yml", workflow)
    shutil.copy2(ROOT / "apps" / "api" / "src" / "flo" / "kernel" / "config.py", config)
    shutil.copy2(ROOT / "apps" / "api" / "scripts" / "check_deploy_resources.py", script)
    clean_workflow = workflow.read_bytes()
    source = workflow.read_text(encoding="utf-8")
    planted = source.replace("," + reference, "", 1)
    assert planted != source, "the deploy step must map the secret"
    workflow.write_text(planted, encoding="utf-8")
    command = [sys.executable, str(script), "--workflow", str(workflow), "--config", str(config)]
    assert_rejects(run_gate(command, cwd=project), "MISSING", reference)
    workflow.write_bytes(clean_workflow)
    assert_accepts(run_gate(command, cwd=project))


def test_deploy_resource_check_rejects_a_missing_mfa_secret_and_then_passes(
    tmp_path: Path,
) -> None:
    project = tmp_path / "repo"
    workflow = project / ".github" / "workflows" / "ci.yml"
    config = project / "apps" / "api" / "src" / "flo" / "kernel" / "config.py"
    script = project / "apps" / "api" / "scripts" / "check_deploy_resources.py"
    workflow.parent.mkdir(parents=True)
    config.parent.mkdir(parents=True)
    script.parent.mkdir(parents=True)
    shutil.copy2(ROOT / ".github" / "workflows" / "ci.yml", workflow)
    shutil.copy2(ROOT / "apps" / "api" / "src" / "flo" / "kernel" / "config.py", config)
    shutil.copy2(ROOT / "apps" / "api" / "scripts" / "check_deploy_resources.py", script)
    clean_workflow = workflow.read_bytes()
    source = workflow.read_text(encoding="utf-8")
    planted = source.replace(
        ",MFA_ENCRYPTION_KEY=flo-mfa-encryption-key:latest",
        "",
        1,
    )
    assert planted != source, "the deploy step must map the MFA encryption-key secret"
    workflow.write_text(planted, encoding="utf-8")
    command = [
        sys.executable,
        str(script),
        "--workflow",
        str(workflow),
        "--config",
        str(config),
    ]

    assert_rejects(
        run_gate(command, cwd=project),
        "MISSING",
        "MFA_ENCRYPTION_KEY=flo-mfa-encryption-key:latest",
    )
    workflow.write_bytes(clean_workflow)
    assert_accepts(run_gate(command, cwd=project))


def test_deploy_resource_check_accepts_the_current_workflow() -> None:
    command = [
        sys.executable,
        str(ROOT / "apps" / "api" / "scripts" / "check_deploy_resources.py"),
    ]

    assert_accepts(run_gate(command, cwd=ROOT))


def test_deploy_resource_check_rejects_a_missing_origin_secret_mapping_and_then_passes(
    tmp_path: Path,
) -> None:
    project = tmp_path / "repo"
    workflow = project / ".github" / "workflows" / "ci.yml"
    config = project / "apps" / "api" / "src" / "flo" / "kernel" / "config.py"
    script = project / "apps" / "api" / "scripts" / "check_deploy_resources.py"
    workflow.parent.mkdir(parents=True)
    config.parent.mkdir(parents=True)
    script.parent.mkdir(parents=True)
    shutil.copy2(ROOT / ".github" / "workflows" / "ci.yml", workflow)
    shutil.copy2(ROOT / "apps" / "api" / "src" / "flo" / "kernel" / "config.py", config)
    shutil.copy2(ROOT / "apps" / "api" / "scripts" / "check_deploy_resources.py", script)
    clean_workflow = workflow.read_bytes()
    source = workflow.read_text(encoding="utf-8")
    planted = source.replace(
        ",ORIGIN_SHARED_SECRET=flo-origin-shared-secret:latest",
        "",
        1,
    )
    assert planted != source, "the deploy step must map the origin shared secret"
    workflow.write_text(planted, encoding="utf-8")
    command = [
        sys.executable,
        str(script),
        "--workflow",
        str(workflow),
        "--config",
        str(config),
    ]

    assert_rejects(
        run_gate(command, cwd=project),
        "MISSING",
        "ORIGIN_SHARED_SECRET=flo-origin-shared-secret:latest",
    )
    workflow.write_bytes(clean_workflow)
    assert_accepts(run_gate(command, cwd=project))


def test_release_workflow_policy_rejects_a_nonblocking_image_scan_and_then_passes() -> None:
    source = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    image_scan = workflow_step(source, "Scan built API image")
    violation = source.replace(
        image_scan,
        image_scan.replace("exit-code: '1'", "exit-code: '0'"),
        1,
    )

    with pytest.raises(AssertionError):
        assert_release_workflow_policy(violation)
    assert_release_workflow_policy(source)


def test_release_workflow_policy_rejects_an_unlimited_sarif_severity_scan_and_then_passes() -> None:
    source = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    image_scan = workflow_step(source, "Scan built API image")
    violation = source.replace(
        image_scan,
        image_scan.replace("limit-severities-for-sarif: true", "limit-severities-for-sarif: false"),
        1,
    )

    with pytest.raises(AssertionError):
        assert_release_workflow_policy(violation)
    assert_release_workflow_policy(source)


def test_migration_workflow_policy_rejects_a_shell_command_and_then_passes() -> None:
    source = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    violation = source.replace("--command python", "--command /bin/sh", 1)

    with pytest.raises(AssertionError):
        assert_migration_workflow_policy(violation)
    assert_migration_workflow_policy(source)


def test_manual_deploy_condition_rejects_feature_ref_and_accepts_milestone_ref() -> None:
    source = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")

    assert not evaluate_deploy_condition(
        source,
        "workflow_dispatch",
        "refs/heads/feature/x",
    )
    assert evaluate_deploy_condition(
        source,
        "workflow_dispatch",
        "refs/heads/milestone/M0-rails",
    )
    assert evaluate_deploy_condition(source, "push", "refs/heads/main")
    assert not evaluate_deploy_condition(source, "push", "refs/heads/milestone/M0-rails")


def test_registry_prune_workflow_rejects_a_missing_verification_input_and_then_passes() -> None:
    source = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    violation = source.replace(
        '--current-image "${{ steps.push.outputs.digest }}"',
        "--current-image removed",
        1,
    )

    with pytest.raises(AssertionError):
        assert_registry_prune_policy(violation)
    assert_registry_prune_policy(source)


@pytest.mark.parametrize(
    "violation",
    (
        "absolute-api",
        "missing-host-guard",
        "missing-absolute-guard",
        "missing-ingress",
        "missing-origin-secret",
        "missing-worker-secret",
        "missing-quota-cron",
        "wrong-route",
        "wildcard-well-known",
    ),
)
def test_single_origin_release_policy_rejects_d17_violations_and_then_passes(
    violation: str,
) -> None:
    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    production_environment = (ROOT / "apps" / "web" / ".env.production").read_text(encoding="utf-8")
    worker_configuration = (ROOT / "infra" / "cloudflare" / "wrangler.toml").read_text(
        encoding="utf-8"
    )
    planted_workflow = workflow
    planted_environment = production_environment
    planted_worker = worker_configuration
    if violation == "absolute-api":
        planted_environment = production_environment.replace(
            "VITE_API_BASE_URL=/api",
            "VITE_API_BASE_URL=https://api.example.test",
        )
    elif violation == "missing-host-guard":
        planted_workflow = workflow.replace(
            'grep -RIlF -- "$cloud_run_host" apps/web/dist',
            "true",
        )
    elif violation == "missing-absolute-guard":
        planted_workflow = workflow.replace(
            "https?://xlr8flo\\.summello\\.com/api",
            "removed-absolute-api-guard",
        )
    elif violation == "missing-ingress":
        planted_workflow = workflow.replace("--ingress all", "--ingress unspecified")
    elif violation == "missing-origin-secret":
        planted_workflow = workflow.replace(
            ",ORIGIN_SHARED_SECRET=flo-origin-shared-secret:latest",
            "",
        )
    elif violation == "missing-worker-secret":
        planted_worker = worker_configuration.replace(
            'required = ["ORIGIN_SHARED_SECRET"]',
            "required = []",
        )
    elif violation == "missing-quota-cron":
        planted_worker = worker_configuration.replace(
            'crons = ["*/15 * * * *"]',
            "crons = []",
        )
    elif violation == "wildcard-well-known":
        planted_worker = worker_configuration.replace(
            "/.well-known/oauth-authorization-server", "/.well-known/*"
        )
        assert planted_worker != worker_configuration
    else:
        planted_worker = worker_configuration.replace(
            "xlr8flo.summello.com/api/*",
            "api.xlr8flo.summello.com/*",
        )

    with pytest.raises(AssertionError):
        assert_single_origin_release_policy(
            planted_workflow,
            planted_environment,
            planted_worker,
        )
    assert_single_origin_release_policy(
        workflow,
        production_environment,
        worker_configuration,
    )


def test_production_runbook_and_spa_environment_keep_release_configuration_external() -> None:
    production_env = (ROOT / "apps" / "web" / ".env.production").read_text(encoding="utf-8")
    configured_names = {
        line.partition("=")[0]
        for line in production_env.splitlines()
        if line and not line.startswith("#")
    }
    setup = (ROOT / "infra" / "SETUP.md").read_text(encoding="utf-8")

    assert configured_names == {"VITE_API_BASE_URL"}
    assert "VITE_API_BASE_URL=/api" in production_env
    assert "Full (strict)" in setup
    assert "Strict-Transport-Security" in setup
    assert "gcloud run services update-traffic flo-api" in setup
    assert "credentials_json" in setup
    assert "not part of this deployment" in setup


def test_production_runbook_names_every_required_resource_and_verification() -> None:
    setup = (ROOT / "infra" / "SETUP.md").read_text(encoding="utf-8")
    required = {
        "Workload Identity Federation": "GCP WIF",
        "Pooled connection": "Neon pooled endpoint",
        "flo-attachments": "private R2 bucket",
        "flo-database-url": "database secret",
        "flo-r2-access-key-id": "R2 access-key secret",
        "flo-r2-secret-access-key": "R2 secret-key secret",
        "flo-resend-api-key": "Resend API-key secret",
        "flo-origin-shared-secret": "origin-authentication secret",
        "roles/monitoring.viewer": "Cloud Monitoring reader",
        "roles/artifactregistry.reader": "Artifact Registry reader",
        "R2_ENDPOINT_URL": "R2 runtime endpoint",
        "python -m flo.kernel.storage": "R2 round-trip smoke",
        "/internal/health/quota": "quota verification",
        "wrangler secret put ORIGIN_SHARED_SECRET": "Worker secret provisioning",
        "Exactly three digests must remain": "registry verification",
        "Rollback to this deployment": "Pages rollback",
        "gcloud run services update-traffic flo-api": "API rollback",
    }

    missing = [label for text, label in required.items() if text not in setup]
    assert not missing, f"MISSING production setup instructions: {', '.join(missing)}"


def test_gitleaks_rejects_fake_aws_key_and_then_passes(tmp_path: Path) -> None:
    project = tmp_path / "repo"
    project.mkdir()
    shutil.copy2(ROOT / ".gitleaks.toml", project)
    violation = project / "credentials.py"
    shutil.copy2(FIXTURES / "aws_key.py", violation)
    violation.write_text(
        violation.read_text(encoding="utf-8").replace("<PLANTED>", ""),
        encoding="utf-8",
    )
    commit_repository(project)
    command = ["gitleaks", "detect", "--no-banner", "--verbose"]

    assert_rejects(run_gate(command, cwd=project), "credentials.py", "aws-access-token")
    violation.unlink()
    shutil.rmtree(project / ".git")
    commit_repository(project)
    assert_accepts(run_gate(command, cwd=project))


def test_mypy_strict_rejects_untyped_function_and_then_passes(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    (source / "typed.py").write_text(
        "def typed(value: str) -> str:\n    return value\n", encoding="utf-8"
    )
    violation = source / "untyped.py"
    shutil.copy2(FIXTURES / "untyped.py", violation)
    command = [sys.executable, "-m", "mypy", "--strict", "--no-color-output", str(source)]

    assert_rejects(run_gate(command, cwd=tmp_path), "untyped.py", "no-untyped-def")
    violation.unlink()
    assert_accepts(run_gate(command, cwd=tmp_path))


def test_roadmap_check_rejects_rendered_drift_and_then_passes(tmp_path: Path) -> None:
    project = copy_flo(tmp_path)
    (project / "docs").mkdir()
    (project / "agents" / "roadmap.yaml").write_text(
        json.dumps(
            {
                "milestones": [
                    {
                        "id": "M0",
                        "name": "Rails",
                        "goal": "Ship rails",
                        "branch": "milestone/M0-rails",
                    }
                ],
                "epics": [
                    {
                        "id": "E01",
                        "name": "Platform",
                        "milestone": "M0",
                        "stories": [
                            {
                                "id": "E01-S07",
                                "t": "Gate self-tests",
                                "k": "chore",
                                "s": "M",
                                "reqs": ["SEC-012"],
                                "dep": [],
                                "st": "todo",
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    plan = project / "docs" / "claude-plan.md"
    plan.write_text("<!-- ROADMAP:BEGIN -->\n<!-- ROADMAP:END -->\n", encoding="utf-8")
    (project / "agents" / "project-memory.md").write_text(
        "<!-- STATE:BEGIN -->\n<!-- STATE:END -->\n", encoding="utf-8"
    )
    yaml_module = project / "yaml.py"
    shutil.copy2(FIXTURES / "yaml.py", yaml_module)
    command = [sys.executable, "agents/scripts/flo", "roadmap"]
    assert_accepts(run_gate(command, cwd=project, python_path=project))
    clean_plan = plan.read_bytes()
    shutil.copy2(FIXTURES / "rendered_drift.md", plan)

    assert_rejects(
        run_gate([*command, "--check"], cwd=project, python_path=project),
        "docs/claude-plan.md §5 is stale",
    )
    plan.write_bytes(clean_plan)
    assert_accepts(run_gate([*command, "--check"], cwd=project, python_path=project))


def test_score_check_rejects_rendered_drift_and_then_passes(tmp_path: Path) -> None:
    project = copy_flo(tmp_path)
    shutil.copy2(ROOT / "agents" / "scorecard.json", project / "agents")
    scorecard = project / "agents" / "SCORECARD.md"
    shutil.copy2(ROOT / "agents" / "SCORECARD.md", scorecard)
    clean_scorecard = scorecard.read_bytes()
    shutil.copy2(FIXTURES / "rendered_drift.md", scorecard)
    command = [sys.executable, "agents/scripts/flo", "score", "--check"]

    assert_rejects(run_gate(command, cwd=project), "agents/SCORECARD.md is stale")
    scorecard.write_bytes(clean_scorecard)
    assert_accepts(run_gate(command, cwd=project))


def test_run_check_fails_when_required_tool_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    flo = load_flo()
    exit_127 = tmp_path / "exit_127.py"
    exit_127.write_text("raise SystemExit(127)\n", encoding="utf-8")
    monkeypatch.setattr(
        flo,
        "CHECKS",
        [
            ("missing-executable", ["missing-e01-s07-tool"]),
            ("exit-127", [sys.executable, str(exit_127)]),
        ],
    )
    monkeypatch.setattr(flo, "M0_MISSING_TOOL_OPTOUTS", {})

    assert flo.run_check(tmp_path) is False
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exit_status:
        flo.cmd_check([])
    assert exit_status.value.code == 1
    gate_output = capsys.readouterr().out
    assert "missing-executable" in gate_output
    assert "exit-127" not in gate_output  # fail-fast: nothing runs after the first red

    monkeypatch.setattr(flo, "CHECKS", [("exit-127", [sys.executable, str(exit_127)])])
    assert flo.run_check(tmp_path) is False
    assert "exit-127" in capsys.readouterr().out


def test_run_check_honours_only_named_missing_tool_opt_out(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    flo = load_flo()
    monkeypatch.setattr(flo, "CHECKS", [("future-gate", ["missing-e01-s07-tool"])])
    monkeypatch.setattr(
        flo,
        "M0_MISSING_TOOL_OPTOUTS",
        {"future-gate": "not delivered; remove in E99-S99"},
    )

    assert flo.run_check(tmp_path) is True
    assert "remove in E99-S99" in capsys.readouterr().out


def test_run_check_points_pytest_at_local_postgres(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flo = load_flo()
    observed_environment: dict[str, str] = {}

    def successful_check(*args: object, **kwargs: object) -> subprocess.CompletedProcess[str]:
        environment = kwargs["env"]
        assert isinstance(environment, dict)
        observed_environment.update(environment)
        return subprocess.CompletedProcess(args, 0, "", "")

    recreated: list[Path] = []

    def fake_fresh_database(cwd: Path) -> str:
        recreated.append(cwd)
        return str(flo.test_database_url(cwd))

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(flo, "CHECKS", [("pytest", ["pytest"])])
    monkeypatch.setattr(flo, "fresh_test_database", fake_fresh_database)
    monkeypatch.setattr(flo.subprocess, "run", successful_check)

    assert flo.run_check(tmp_path) is True
    assert recreated == [tmp_path]
    expected = flo.test_database_url(tmp_path)
    assert expected.startswith(flo.LOCAL_POSTGRES + "flo_test_")
    assert observed_environment["DATABASE_URL"] == expected
    assert observed_environment["TEST_DATABASE_URL"] == expected


def test_the_fast_test_server_is_used_only_while_it_answers() -> None:
    flo = load_flo()
    with socket.create_server(("127.0.0.1", 0)) as server:
        fast = f"postgresql://u:p@127.0.0.1:{server.getsockname()[1]}/"
        assert flo.local_postgres(fast, "shared") == fast
    assert flo.local_postgres(fast, "shared") == "shared"


def test_story_pytest_runs_every_file_once_and_fails_on_any_red_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flo = load_flo()
    folder = tmp_path / "apps/api/tests/org"
    folder.mkdir(parents=True)
    names = [f"apps/api/tests/org/test_{n}.py" for n in "abcdef"]
    for name in names:
        (tmp_path / name).write_text("")
    (folder / "helpers.py").write_text("")
    ran: list[tuple[str, str]] = []
    red: set[str] = set()

    def record(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert cmd[:2] == ["pytest", "-q"]
        env = kwargs["env"]
        assert env["DATABASE_URL"] == env["TEST_DATABASE_URL"]
        ran.append((cmd[2], env["DATABASE_URL"]))
        return subprocess.CompletedProcess(cmd, int(cmd[2] in red), f"output of {cmd[2]}", "")

    monkeypatch.delenv("DATABASE_URL", raising=False)
    monkeypatch.setattr(flo, "CHECKS", [])
    # The folder and a file inside it: the file runs once, not twice.
    monkeypatch.setattr(
        flo,
        "story_checks",
        lambda cwd: [("story pytest", ["pytest", "-q", "apps/api/tests/org", names[0]])],
    )
    monkeypatch.setattr(flo, "fresh_test_database", lambda cwd, suffix: f"db{suffix}")
    monkeypatch.setattr(flo.subprocess, "run", record)

    assert flo.run_check(tmp_path, "light") is True
    assert sorted(file for file, _ in ran) == names
    assert {db for _, db in ran} <= {"db_w0", "db_w1", "db_w2", "db_w3"}

    for name in names:
        red.clear()
        red.add(name)
        assert flo.run_check(tmp_path, "light") is False


def test_each_worktree_gets_its_own_test_database(tmp_path: Path) -> None:
    """Parallel trains share one Postgres; a shared database name lets one gate reset another's."""
    flo = load_flo()
    first, second = tmp_path / "xlr8flo-E09-S01", tmp_path / "xlr8flo-E10-S01"

    assert flo.test_database_url(first) == flo.test_database_url(first)
    assert flo.test_database_url(first) != flo.test_database_url(second)


@pytest.mark.parametrize(
    ("kind", "tags", "busy", "author", "reviewers"),
    [
        ("crud", ["money"], {}, "sonnet", ["codex"]),  # gated: codex reviews, opus_final adds Opus
        ("crud", [], {}, "sonnet", ["codex"]),
        ("crud", [], {"A": 1}, "sonnet", ["codex"]),  # one account full, the other still free
        ("crud", [], {"A": 1, "B": 1}, "opencode-nemotron", ["codex"]),  # overflow lane
        ("engine", [], {"A": 1, "B": 1}, "codex", ["qwen"]),  # codex never reviews itself
        ("crud", ["money"], {"A": 1, "B": 1}, "codex", ["qwen"]),  # gated keeps the free author off
    ],
)
def test_assignment_routes_authors_by_priority_and_free_slots(
    monkeypatch: pytest.MonkeyPatch,
    kind: str,
    tags: list[str],
    busy: dict[str, int],
    author: str,
    reviewers: list[str],
) -> None:
    """Sonnet authors while an account has a free slot; every story gets one reviewer that is
    not its author, and a gated story also needs Opus."""
    flo = load_flo()
    story = {"id": "E99-S01", "t": "planted", "k": kind, "s": "M", "tags": tags}
    monkeypatch.setattr(
        flo, "roadmap", lambda: {"epics": [{"id": "E99", "milestone": "M9", "stories": [story]}]}
    )
    monkeypatch.setattr(flo, "state", lambda: {})
    monkeypatch.setattr(flo, "worker_load", lambda name: busy)
    # The routing-relevant slice of agents/agents.yaml, inline: CI's venv has no PyYAML.
    gated = ["money", "auth", "security", "migration", "concurrency"]
    fleet = {
        "policy": {
            "min_reviewers": 1,
            "opus_final_required_tags": gated,
            "ungated_reviewers": ["codex", "qwen"],
            "author_priority": ["sonnet", "opencode-nemotron", "codex"],
        },
        "agents": {
            "opus": {"metered": "rate", "roles": ["final_review"], "allowed_kinds": []},
            "sonnet": {
                "metered": "rate",
                "roles": ["author"],
                "allowed_kinds": ["engine", "crud", "ui"],
                "accounts": {"A": "~/a", "B": "~/b"},
                "max_workers_per_account": 1,
            },
            "codex": {
                "metered": "rate",
                "roles": ["author", "review"],
                "allowed_kinds": [
                    "ledger",
                    "concurrency",
                    "migration",
                    "security",
                    "engine",
                    "api",
                    "chore",
                    "ui",
                    "crud",
                ],
                "prefer_tags": ["money", "concurrency", "migration", "security"],
            },
            "opencode-nemotron": {
                "metered": "none",
                "roles": ["author", "review"],
                "allowed_kinds": ["crud", "ui", "api", "chore", "docs", "test"],
                "avoid_tags": gated,
            },
            "qwen": {
                "metered": "spend",
                "roles": ["author", "review"],
                "allowed_kinds": [],
                "monthly_budget_usd": 20,
            },
        },
    }
    monkeypatch.setattr(flo, "load_yaml", lambda path: fleet)

    out = flo.cmd_assign(["E99-S01"])

    assert (out["author"], out["reviewers"]) == (author, reviewers)
    assert out["opus_final"] is bool(tags)


def test_worker_load_counts_only_stories_whose_author_is_working(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flo = load_flo()
    rows = {"E99-S01": "in_progress", "E99-S02": "review", "E99-S03": "done", "E99-S04": "design"}
    for sid in rows:
        (tmp_path / sid).mkdir()
        (tmp_path / sid / "task.json").write_text(
            json.dumps({"author": "sonnet", "sessions": {"sonnet": {"account": "B"}}})
        )
    monkeypatch.setattr(
        flo,
        "roadmap",
        lambda: {"epics": [{"stories": [{"id": sid, "st": st} for sid, st in rows.items()]}]},
    )
    monkeypatch.setattr(flo, "worktree_path", lambda sid: tmp_path / sid)
    assert flo.worker_load("sonnet") == {"B": 2}  # in_progress and design; review holds no session


def test_account_picker_balances_load_and_resumes_a_recorded_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    flo = load_flo()
    task = tmp_path / "task.json"
    task.write_text(json.dumps({"author": "sonnet"}))
    cfg = {"accounts": {"A": "default", "B": "~/b"}, "max_workers_per_account": 2}
    saved: dict[str, Any] = {"last_account": {"sonnet": "B"}}
    load = {"A": 1}
    monkeypatch.setattr(flo, "worktree_path", lambda sid: tmp_path)
    monkeypatch.setattr(flo, "load_yaml", lambda path: {"agents": {"sonnet": cfg}})
    monkeypatch.setattr(flo, "worker_load", lambda name: load)
    monkeypatch.setattr(flo, "state", lambda: saved)
    monkeypatch.setattr(flo, "save_state", saved.update)
    monkeypatch.delenv("FLO_ACCOUNT", raising=False)  # a worker session pins its own account

    flo.cmd_account(["E99-S01"])
    kind, config_dir, session, account = capsys.readouterr().out.split()
    # B is less loaded, even though it went last
    assert (kind, config_dir, account) == ("new", str(Path("~/b").expanduser()), "B")
    rec = json.loads(task.read_text())["sessions"]["sonnet"]
    assert (rec["account"], rec["id"]) == ("B", session)

    flo.cmd_account(["E99-S01"])  # a second launch of the same story resumes, never forks
    assert capsys.readouterr().out.split() == [
        "resume",
        str(Path("~/b").expanduser()),
        session,
        "B",
    ]

    # the supervisor hands a story over when its account is capped: a fresh session on the other one
    monkeypatch.setenv("FLO_ACCOUNT", "A")
    flo.cmd_account(["E99-S01"])  # a pin alone never moves a recorded session
    assert capsys.readouterr().out.split()[0] == "resume"
    monkeypatch.setenv("FLO_HANDOVER", "1")
    flo.cmd_account(["E99-S01"])
    kind, config_dir, moved, account = capsys.readouterr().out.split()
    assert (kind, config_dir, account) == ("handover", "-", "A")
    rec = json.loads(task.read_text())["sessions"]["sonnet"]
    assert (rec["id"], rec["account"]) == (moved, "A")
    assert rec["handover_from"] == {"id": session, "account": "B"}
    flo.cmd_account(["E99-S01"])  # already there: the next launch resumes the new session
    assert capsys.readouterr().out.split()[::2] == ["resume", moved]
    monkeypatch.delenv("FLO_ACCOUNT")
    monkeypatch.delenv("FLO_HANDOVER")

    task.write_text(json.dumps({"author": "sonnet"}))
    load.update({"B": 2})
    flo.cmd_account(["E99-S01"])  # A is the default login: CLAUDE_CONFIG_DIR must be unset, not set
    assert capsys.readouterr().out.split()[1:4:2] == ["-", "A"]

    task.write_text(json.dumps({"author": "sonnet"}))
    load.update({"A": 2, "B": 2})
    with pytest.raises(SystemExit):
        flo.cmd_account(["E99-S01"])


def test_run_check_leaves_a_configured_database_alone(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """CI configures DATABASE_URL; flo must never drop a database it was handed."""
    flo = load_flo()

    def refuse(cwd: Path) -> str:
        raise AssertionError("dropped a configured database")

    monkeypatch.setenv("DATABASE_URL", "postgresql://ci/flo_test")
    monkeypatch.setattr(flo, "CHECKS", [("pytest", ["pytest"])])
    monkeypatch.setattr(flo, "fresh_test_database", refuse)
    monkeypatch.setattr(
        flo.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 0, "", "")
    )

    assert flo.run_check(tmp_path) is True


def story_repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """A git repo with a milestone branch and a story branch checked out, like a worktree."""
    for key, value in {
        "GIT_AUTHOR_NAME": "gate",
        "GIT_COMMITTER_NAME": "gate",
        "GIT_AUTHOR_EMAIL": "gate@example.invalid",
        "GIT_COMMITTER_EMAIL": "gate@example.invalid",
    }.items():
        monkeypatch.setenv(key, value)
    repo = tmp_path / "wt"
    repo.mkdir()

    def sh(*args: str) -> None:
        subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)

    sh("init", "--quiet", "-b", "milestone/M9")
    (repo / ".gitignore").write_text("task.json\n")
    (repo / "README").write_text("base\n")
    sh("add", ".")
    sh("commit", "--quiet", "-m", "base")
    sh("checkout", "--quiet", "-b", "story/E99-S01")
    (repo / "task.json").write_text(
        json.dumps({"milestone_branch": "milestone/M9", "branch": "story/E99-S01"})
    )
    return repo


def commit(repo: Path, path: str, text: str = "x\n") -> str:
    (repo / path).parent.mkdir(parents=True, exist_ok=True)
    (repo / path).write_text(text)
    subprocess.run(["git", "add", path], cwd=repo, check=True, capture_output=True)
    subprocess.run(
        ["git", "commit", "--quiet", "-m", path], cwd=repo, check=True, capture_output=True
    )
    return subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=repo, check=True, capture_output=True, text=True
    ).stdout.strip()


def test_gate_reuses_a_green_tree_and_reruns_when_it_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """submit and done ran the same 35-minute check on one tree; the second must be a cache hit,
    and any change to the tree, committed or not, must run it again."""
    flo = load_flo()
    repo = story_repo(tmp_path, monkeypatch)
    runs: list[str] = []

    def run_check(cwd: Path, profile: str = "full") -> bool:
        runs.append(profile)
        return True

    monkeypatch.setattr(flo, "run_check", run_check)

    assert flo.checked(repo, "light") and flo.checked(repo, "light")
    assert runs == ["light"]
    assert flo.checked(repo, "full") and runs == ["light", "full"]  # a profile is not a substitute

    commit(repo, "apps/api/src/changed.py")
    assert flo.checked(repo, "full") and runs == ["light", "full", "full"]

    (repo / "README").write_text("dirty\n")
    assert flo.checked(repo, "full") and flo.checked(repo, "full")
    assert runs == ["light", "full", "full", "full", "full"]  # never cached while dirty


def test_gated_story_needs_green_ci_on_the_commit_it_submitted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flo = load_flo()
    repo = story_repo(tmp_path, monkeypatch)
    sha = commit(repo, "apps/api/src/story.py")
    pkt = {"branch": "story/E99-S01", "submitted_sha": sha}
    runs: list[dict[str, object]] = []
    monkeypatch.setattr(flo, "gh_runs", lambda branch: runs)

    assert "no submitted_sha" in flo.story_ci_failure({"branch": "b"}, repo)
    assert "no CI run" in flo.story_ci_failure(pkt, repo)
    runs[:] = [{"headSha": "0" * 40, "status": "completed", "conclusion": "success"}]
    assert "no CI run" in flo.story_ci_failure(pkt, repo)  # green on another commit is not green
    runs[:] = [{"headSha": sha, "status": "in_progress", "conclusion": ""}]
    assert "still in_progress" in flo.story_ci_failure(pkt, repo)
    runs[:] = [{"headSha": sha, "status": "completed", "conclusion": "failure", "databaseId": 7}]
    assert "failure" in flo.story_ci_failure(pkt, repo)
    runs[:] = [{"headSha": sha, "status": "completed", "conclusion": "success"}]
    assert flo.story_ci_failure(pkt, repo) is None

    # finish merges the milestone in; other stories' commits arriving that way are not story changes
    subprocess.run(["git", "checkout", "--quiet", "milestone/M9"], cwd=repo, check=True)
    commit(repo, "apps/api/src/other_story.py")
    subprocess.run(["git", "checkout", "--quiet", "story/E99-S01"], cwd=repo, check=True)
    subprocess.run(
        ["git", "merge", "--quiet", "--no-edit", "milestone/M9"],
        cwd=repo,
        check=True,
        capture_output=True,
    )
    assert flo.story_ci_failure(pkt, repo) is None

    commit(repo, "apps/api/src/after_review.py")
    assert "never CI'd" in flo.story_ci_failure(pkt, repo)


def test_light_profile_skips_full_suites_and_runs_the_story_tests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flo = load_flo()
    repo = story_repo(tmp_path, monkeypatch)
    commit(repo, "apps/api/tests/budget/test_story.py")
    commit(repo, "apps/api/tests/budget/helpers.py")
    commit(repo, "migrations/20991231_0099_story.py")  # the repo-root path real migrations use
    commit(repo, "apps/web/tests/e2e/story.spec.ts")
    commit(repo, "apps/web/src/Story.tsx")
    (repo / "apps/api/tests/org").mkdir(parents=True)  # the module's suite, untouched by the story
    commit(repo, "apps/api/src/flo/modules/org/master_kinds.py")  # module source, suite untouched
    commit(repo, "apps/api/src/flo/modules/ghost/service.py")  # no tests/ghost: nothing to add
    commit(repo, "apps/api/src/flo/modules/budget/service.py")  # tests/budget edited: no dir

    assert flo.story_checks(repo) == [
        (
            "story pytest",
            [
                "pytest",
                "-q",
                "apps/api/tests/authz/test_baseline_grants.py",
                "apps/api/tests/budget/test_story.py",
                "apps/api/tests/gates/test_gates_bite.py",
                "apps/api/tests/isolation/test_ci_guards.py",
                "apps/api/tests/kernel/test_migrate.py",
                "apps/api/tests/org",
            ],
        ),
        (
            "story e2e",
            [
                "npm",
                "--prefix",
                "apps/web",
                "run",
                "test:e2e",
                "--",
                "--project=main",
                "tests/e2e/story.spec.ts",
            ],
        ),
    ]

    ran: list[str] = []
    monkeypatch.setenv("DATABASE_URL", "postgresql://ci/flo_test")
    monkeypatch.setattr(
        flo, "CHECKS", [("ruff", ["ruff"]), ("pytest", ["pytest"]), ("e2e+axe", ["e2e"])]
    )

    real_run = subprocess.run

    def record(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "git":
            return real_run(cmd, **kwargs)
        ran.append(" ".join(cmd))
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(flo.subprocess, "run", record)
    assert flo.run_check(repo, "light") is True
    assert ran[0] == "ruff" and "pytest" not in ran and "e2e" not in ran
    story = "apps/api/tests/budget/test_story.py"
    assert any(r.startswith("pytest -q") and story in r for r in ran)


def test_ci_watch_marks_red_once_and_reaps_green_merged_stories(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The monitor is what turns 'merge without waiting for CI' into a safe rule: a red run must
    reach the planner, and a worktree must never be dropped before its CI is green."""
    flo = load_flo()
    stories = [
        {"id": "E99-S01", "st": "done"},
        {"id": "E99-S02", "st": "review"},
        {"id": "E99-S03", "st": "done"},
        {"id": "E99-S04", "st": "done"},  # merged; its branch run red, fixed on the milestone
    ]
    monkeypatch.setattr(flo, "ROOT", tmp_path)
    monkeypatch.setattr(
        flo,
        "roadmap",
        lambda: {
            "milestones": [{"id": "M9", "branch": "milestone/M9"}],
            "epics": [{"id": "E99", "milestone": "M9", "stories": stories}],
        },
    )
    monkeypatch.setattr(flo, "worktree_path", lambda sid: tmp_path / sid)
    for s in stories:
        (tmp_path / s["id"]).mkdir()
        (tmp_path / s["id"] / "task.json").write_text(
            json.dumps(
                {
                    "branch": f"story/{s['id']}",
                    "submitted_sha": f"sha-{s['id']}",
                    "milestone_branch": "milestone/M9",
                }
            )
        )

    def run(sha: str, conclusion: str, status: str = "completed") -> dict[str, object]:
        return {"headSha": sha, "status": status, "conclusion": conclusion, "databaseId": 1}

    runs = {
        "story/E99-S01": [run("sha-E99-S01", "success")],
        "story/E99-S02": [run("sha-E99-S02", "failure")],
        "story/E99-S03": [run("sha-E99-S03", "", "in_progress")],
        "story/E99-S04": [run("sha-E99-S04", "failure")],
        "milestone/M9": [run("m-head", "failure"), run("m-old", "success")],
    }
    monkeypatch.setattr(flo, "gh_runs", lambda branch: runs[branch])
    views: list[str] = []

    def gh_view(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        views.append(cmd[3])
        return subprocess.CompletedProcess(cmd, 0, "backend\tpytest\tFAILED test_story\n", "")

    monkeypatch.setattr(flo.subprocess, "run", gh_view)
    reaped: list[str] = []

    def reap(argv: list[str]) -> None:
        reaped.append(argv[0])
        shutil.rmtree(tmp_path / argv[0])  # as flo reap removes the worktree

    monkeypatch.setattr(flo, "cmd_reap", reap)
    holds: set[tuple[str, str]] = set()  # (story, milestone sha) pairs whose squash is in the sha
    monkeypatch.setattr(flo, "merged_in", lambda sid, sha: (sid, sha) in holds)

    flo.cmd_ci_watch([])
    red = tmp_path / ".scratch" / "E99-S02.ci-red"
    assert "FAILED test_story" in red.read_text()
    assert "\njobs: backend\n" in red.read_text()  # E23-S16: the job name survives the log tail
    assert (tmp_path / ".scratch" / "M9.ci-red").exists()
    assert reaped == ["E99-S01"]  # S03 is merged but its CI has not finished: keep the worktree

    flo.cmd_ci_watch([])
    assert len(views) == 3  # the same red runs are not fetched and reported again

    runs["story/E99-S02"] = [run("sha-E99-S02", "success")]
    runs["milestone/M9"] = [run("m-fix", "success")]
    flo.cmd_ci_watch([])
    assert not red.exists() and not (tmp_path / ".scratch" / "M9.ci-red").exists()
    assert reaped == ["E99-S01"]  # S02 is green but not merged: nothing to reap
    s04 = tmp_path / ".scratch" / "E99-S04.ci-red"
    assert s04.exists()  # the green milestone head does not hold S04's squash yet

    holds.add(("E99-S04", "m-fix"))
    # a later unrelated red on the milestone head (an e2e flake, 9 Nov) must not hide the green
    # run that holds S04's squash: E13-S21 was re-marked on every tick when only the head counted
    runs["milestone/M9"] = [run("m-flake", "failure"), run("m-fix", "success")]
    flo.cmd_ci_watch([])
    # S04's own run stays red, but a green milestone holding its squash supersedes it (E22-S12,
    # 22 Oct: the marker resumed its author for a fix on every tick).
    assert not s04.exists() and reaped == ["E99-S01", "E99-S04"]

    # a refused reap keeps the worktree; then gh fails on the milestone list (a wake from sleep,
    # 14 Nov) and returns nothing. Unknown is not red: S04 must not be re-marked from its old run.
    (tmp_path / "E99-S04").mkdir()
    (tmp_path / "E99-S04" / "task.json").write_text(
        json.dumps(
            {
                "branch": "story/E99-S04",
                "submitted_sha": "sha-E99-S04",
                "milestone_branch": "milestone/M9",
            }
        )
    )
    runs["milestone/M9"] = []
    flo.cmd_ci_watch([])
    assert not s04.exists()


def _git(repo: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
        cwd=repo,
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


def _carry_repo(tmp_path: Path, story_file: str) -> tuple[Any, Path, dict[str, Any], str, str]:
    """reviewed commit, then a milestone merge, then one story commit touching `story_file`."""
    flo = load_flo()
    repo = tmp_path / "wt"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "story")
    (repo / "a.txt").write_text("a")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    reviewed = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-qb", "ms")
    (repo / "m.txt").write_text("m")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "milestone work")
    _git(repo, "update-ref", "refs/remotes/origin/ms", "HEAD")
    _git(repo, "checkout", "-q", "story")
    _git(repo, "merge", "-q", "--no-ff", "-m", "merge milestone", "ms")
    target = repo / story_file
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("x")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "story change")
    sub = _git(repo, "rev-parse", "HEAD")
    (repo / "task.json").write_text("{}")
    sc = tmp_path / "scratch"
    sc.mkdir()
    return flo, sc, {"milestone_branch": "ms"}, reviewed, sub


def test_carry_forward_moves_the_baseline_only_for_a_generated_client_delta(tmp_path: Path) -> None:
    flo, sc, pkt, reviewed, sub = _carry_repo(tmp_path, "apps/web/src/api/generated/types.ts")
    wt = tmp_path / "wt"
    assert flo._carry(sc, wt, pkt, "S1", "codex", reviewed, sub) == sub
    side = json.loads((sc / "S1.codex.carried.json").read_text())
    assert side["carried_from"] == reviewed and side["carried_to"] == sub
    assert side["paths"] == ["apps/web/src/api/generated/types.ts"]  # the milestone merge adds none
    carried = json.loads((wt / "task.json").read_text())["carried_reviews"]
    assert carried[0]["carried_from"] == reviewed
    assert (sc / "S1.codex.launched").read_text().strip() == sub


def test_carry_forward_refuses_a_delta_with_one_non_generated_path(tmp_path: Path) -> None:
    flo, sc, pkt, reviewed, sub = _carry_repo(tmp_path, "apps/api/src/flo/service.py")
    assert flo._carry(sc, tmp_path / "wt", pkt, "S1", "codex", reviewed, sub) is None
    assert not (sc / "S1.codex.carried.json").exists()
    assert not (sc / "S1.codex.launched").exists()


def test_carry_forward_carries_a_milestone_only_merge(tmp_path: Path) -> None:
    flo, sc, pkt, reviewed, sub = _carry_repo(tmp_path, "apps/web/src/api/generated/x.ts")
    wt = tmp_path / "wt"
    merge = _git(wt, "rev-parse", "HEAD~1")  # the commit before the story change: a bare merge
    assert flo._carry(sc, wt, pkt, "S1", "codex", reviewed, merge) == merge
    assert json.loads((sc / "S1.codex.carried.json").read_text())["paths"] == []


def test_carry_forward_refuses_an_application_edit_made_inside_a_milestone_merge(
    tmp_path: Path,
) -> None:
    flo = load_flo()
    repo = tmp_path / "wt"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "story")
    (repo / "a.py").write_text("a")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "base")
    reviewed = _git(repo, "rev-parse", "HEAD")
    _git(repo, "checkout", "-qb", "ms")
    (repo / "m.txt").write_text("m")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "milestone work")
    _git(repo, "update-ref", "refs/remotes/origin/ms", "HEAD")
    _git(repo, "checkout", "-q", "story")
    _git(repo, "merge", "--no-commit", "--no-ff", "ms")
    (repo / "a.py").write_text("edited while resolving the merge")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", "merge milestone")
    sub = _git(repo, "rev-parse", "HEAD")
    sc = tmp_path / "scratch"
    sc.mkdir()
    assert flo._carry(sc, repo, {"milestone_branch": "ms"}, "S1", "codex", reviewed, sub) is None
    assert not (sc / "S1.codex.carried.json").exists()


def test_facts_counts_launches_on_the_submitted_sha_so_a_void_verdict_retries_once(
    tmp_path: Path,
) -> None:
    flo = load_flo()
    void = {"verdict": "changes_requested", "findings": []}

    def state(sha: str = "s1") -> str:
        return str(flo._verdict(tmp_path, "S1", "codex", void, sha, sha))

    att = tmp_path / "S1.codex.attempts"
    att.write_text("s1\n")
    assert state() == "missing"  # first void: relaunch
    att.write_text("s1\ns1\n")
    assert state() == "malformed"  # second void on the same sha: ask the operator
    assert state("s2") == "missing"  # a new sha counts from one again
    (tmp_path / "S1.codex.log").write_text("stopped at the time cap\n")
    assert str(flo._verdict(tmp_path, "S1", "codex", None, "s1", "s1")) == "malformed"


def test_review_sh_records_one_attempt_line_per_launch() -> None:
    script = (Path(__file__).resolve().parents[4] / "agents/scripts/review.sh").read_text()
    assert 'cat "$SHA.new" >> "$D/$S.$A.attempts"' in script


@pytest.mark.parametrize(
    "literal",
    ["rgb(255 255 255)", "rgba(0, 0, 0, 0.5)", "hsl(210 40% 96%)", "#fff", "#1A1F2A"],
)
def test_colour_gate_rejects_every_css_colour_syntax_and_then_passes(
    tmp_path: Path, literal: str
) -> None:
    """It shipped matching only #rrggbb and oklch(, so a planted rgb() walked straight through."""

    workflow = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    step = workflow_step(
        workflow, "No hardcoded colour outside the token file (design-system MASTER 2.7)"
    )
    body = step.split("run: |", 1)[1]
    # workflow_step stops at the next named step, so an unnamed "- run:" that follows is
    # still in the slice; keep only the indented script lines.
    script = textwrap.dedent(
        "\n".join(line for line in body.split("\n") if not line.lstrip().startswith("- "))
    ).strip("\n")

    styles = tmp_path / "apps" / "web" / "src" / "styles"
    styles.mkdir(parents=True)
    (styles / "tokens.css").write_text(":root { --canvas: oklch(0.988 0.004 258); }\n")
    # Exception E-5: guarded by google-colours.test.ts instead.
    (styles / "google.css").write_text(".google-button { --google-blue: #4285f4; }\n")
    planted = styles / "planted.css"
    planted.write_text(f".planted {{ color: {literal}; }}\n", encoding="utf-8")

    command = ["bash", "-c", script]
    assert_rejects(run_gate(command, cwd=tmp_path), "raw colour outside tokens.css")
    planted.write_text(".planted { color: var(--fg); }\n", encoding="utf-8")
    assert_accepts(run_gate(command, cwd=tmp_path))


def _commit_shape_exit_code(subjects: Sequence[str]) -> int:
    """Run the real governance step against fake `git log` subjects."""

    lines = (ROOT / ".github" / "workflows" / "ci.yml").read_text().splitlines()
    start = lines.index("      - name: Every commit references a story id")
    body = lines[lines.index("        run: |", start) + 1 :]
    block: list[str] = []
    for line in body:
        if line.strip() and not line.startswith("          "):
            break
        block.append(line[10:])
    step = {"run": "\n".join(block)}
    script = step["run"].replace("${{ github.base_ref }}", "main")
    shim = 'git() { if [ "$1" = fetch ]; then return 0; fi; printf "%s\\n" "$SUBJECTS"; }\n'
    result = subprocess.run(
        ["bash", "-c", shim + script],
        env={**os.environ, "SUBJECTS": "\n".join(f"abc1234 {item}" for item in subjects)},
        capture_output=True,
        text=True,
        check=False,
    )
    return result.returncode


def test_commit_shape_gate_accepts_story_and_maintenance_commits_and_rejects_the_rest() -> None:
    accepted = [
        "E01-S08: Production migration runner",
        "Merge pull request #14 from summello/milestone/M0-rails",
        "ci: tighten the gate",
        "fix: a bug",
        "fix(web): ship security headers",
        "fix(ci): colour gate",
        "build: bump cryptography",
        "chore(m0): close review findings",
        "docs: add E01-S08",
    ]
    assert _commit_shape_exit_code(accepted) == 0
    for rejected in ("update stuff", "feat(web): add a thing", "Fixed the bug", "wip"):
        assert _commit_shape_exit_code([*accepted, rejected]) == 1, rejected


def _git(cwd: Path, *args: str) -> str:
    who = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t"}
    env = {**os.environ, **who, "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"}
    r = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True, env=env)
    return r.stdout.strip()


def test_reconcile_proves_a_submit_or_finish_already_happened_and_exits_1_when_unproven(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flo = load_flo()
    remote, root, wt = tmp_path / "remote.git", tmp_path / "root", tmp_path / "root-S1"
    _git(tmp_path, "init", "--bare", str(remote))
    _git(tmp_path, "clone", str(remote), str(wt))
    (wt / "a").write_text("1")
    _git(wt, "add", "a")
    _git(wt, "commit", "-m", "work")
    _git(tmp_path, "init", str(root))
    _git(root, "commit", "--allow-empty", "-m", "E01-S02: other")
    (wt / "task.json").write_text(json.dumps({"branch": "story/S1", "submitted_sha": None}))
    monkeypatch.setattr(flo, "ROOT", root)

    def run(step: str) -> int:
        with pytest.raises(SystemExit) as e:
            flo.cmd_reconcile([step, "S1"])
        return int(e.value.code or 0)

    _git(wt, "checkout", "-b", "story/S1")
    assert run("submit") == 1  # nothing pushed: unproven
    _git(wt, "push", "origin", "story/S1")
    assert run("submit") == 0  # origin equals HEAD
    recorded = json.loads((wt / "task.json").read_text())["submitted_sha"]
    assert recorded == _git(wt, "rev-parse", "HEAD")
    (wt / "a").write_text("2")
    _git(wt, "commit", "-am", "newer")
    assert run("submit") == 1  # HEAD moved past origin
    assert run("finish") == 1  # milestone lacks the squash commit
    _git(root, "commit", "--allow-empty", "-m", "E99-S01: not it")
    assert run("finish") == 1
    _git(root, "commit", "--allow-empty", "-m", "S1: squash")
    assert run("finish") == 0


def _pw_failures(*bodies: str) -> str:
    """Playwright list-reporter failure output: one numbered block per failed test."""
    blocks = [
        f"  {i}) [main] › tests/e2e/s{i}.spec.ts:12:5 › case {i} ──────\n\n    {body}\n"
        for i, body in enumerate(bodies, 1)
    ]
    return "\n".join(blocks) + f"\n  {len(bodies)} failed\n"


_TIMEOUT = "Test timeout of 60000ms exceeded."
_ACTION = "TimeoutError: page.goto: Timeout 30000ms exceeded."
_ASSERT = "Error: expect(locator).toHaveText(expected) failed\n    Timeout: 5000ms"


def _light_e2e_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outputs: list[tuple[int, str]]
) -> tuple[ModuleType, bool, list[list[str]], str]:
    """run_check light with only `story e2e`; each Playwright call returns the next output."""
    flo = load_flo()
    repo = story_repo(tmp_path, monkeypatch)
    commit(repo, "apps/web/tests/e2e/story.spec.ts")
    monkeypatch.setattr(flo, "CHECKS", [])
    flo.LAST_STEPS.clear()
    calls: list[list[str]] = []
    real_run = subprocess.run

    def fake(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "git":
            return real_run(cmd, **kwargs)
        calls.append(cmd)
        code, out = outputs[min(len(calls), len(outputs)) - 1]
        return subprocess.CompletedProcess(cmd, code, out, "")

    monkeypatch.setattr(flo.subprocess, "run", fake)
    return flo, flo.run_check(repo, "light"), calls, ""


def test_story_e2e_timeout_retries_failed_specs_once_and_records_the_flake(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    flo, ok, calls, _ = _light_e2e_run(
        tmp_path, monkeypatch, [(1, _pw_failures(_TIMEOUT, _ACTION)), (0, "2 passed")]
    )
    assert ok is True
    assert len(calls) == 2 and calls[1][-2:] == ["--last-failed", "--workers=1"]
    assert calls[1][:-2] == calls[0]
    assert "flaky under load: tests/e2e/s1.spec.ts tests/e2e/s2.spec.ts" in capsys.readouterr().out
    assert flo.LAST_STEPS == [
        {
            "name": "story e2e",
            "ok": True,
            "flaky": True,
            "specs": ["tests/e2e/s1.spec.ts", "tests/e2e/s2.spec.ts"],
            "attempts": 2,
        }
    ]


def test_story_e2e_second_timeout_stays_red_with_no_third_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ok, calls, _ = _light_e2e_run(
        tmp_path, monkeypatch, [(1, _pw_failures(_TIMEOUT)), (1, _pw_failures(_TIMEOUT))]
    )
    assert ok is False
    assert len(calls) == 2
    out = capsys.readouterr().out
    assert "first run:" in out and "retry (--last-failed --workers=1):" in out


@pytest.mark.parametrize(
    "output",
    [
        _pw_failures(_ASSERT),
        _pw_failures("Error: " + _TIMEOUT + "\n      at story.spec.ts:9:11"),  # thrown by the test
        _pw_failures("Error: page.goto: Timeout 30000ms exceeded."),  # not a TimeoutError
        _pw_failures(_TIMEOUT, _ASSERT),
        _pw_failures(_TIMEOUT + "\n    axe violations: 1"),
        _pw_failures(_TIMEOUT) + "\n  expected no axe violations\n",
        "Error: Cannot find module './x'\n",  # compile/setup error: nothing parseable
        _pw_failures(_TIMEOUT).replace("1 failed", "2 failed"),  # a failure we could not parse
    ],
)
def test_story_e2e_non_timeout_failure_never_retries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, output: str
) -> None:
    _, ok, calls, _ = _light_e2e_run(tmp_path, monkeypatch, [(1, output), (0, "ok")])
    assert ok is False
    assert len(calls) == 1


def test_full_profile_e2e_axe_is_single_attempt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    flo = load_flo()
    repo = story_repo(tmp_path, monkeypatch)
    monkeypatch.setattr(flo, "CHECKS", [("e2e+axe", ["e2e"])])
    calls: list[list[str]] = []

    def fake(cmd: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        return subprocess.CompletedProcess(cmd, 1, _pw_failures(_TIMEOUT), "")

    monkeypatch.setattr(flo.subprocess, "run", fake)
    assert flo.run_check(repo, "full") is False
    assert calls == [["e2e"]]


@pytest.mark.parametrize(
    ("step", "secret", "swapped"),
    [
        (
            "Configure and run migrations before serving the new revision",
            "flo-migrate-database-url:latest",
            "flo-database-url:latest",
        ),
        (
            "Deploy API by immutable digest",
            "flo-database-url:latest",
            "flo-migrate-database-url:latest",
        ),
    ],
)
def test_migration_policy_rejects_each_database_secret_swap(
    step: str, secret: str, swapped: str
) -> None:
    source = (ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    original = workflow_step(source, step)
    planted = original.replace(secret, swapped, 1)
    assert planted != original

    with pytest.raises(AssertionError):
        assert_migration_workflow_policy(source.replace(original, planted))
