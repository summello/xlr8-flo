"""E16-S06: the projects import maps columns to custom fields and validates them by a dry run."""

import asyncio
import csv
import io
from uuid import uuid4

from flo.api.health import app
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.customfields.schemas import DocumentKey, FieldDefinitionCreate, RulePublish
from flo.modules.customfields.service import CustomFieldService, get_values, publish
from flo.modules.imports.templates import REGISTRY
from flo.modules.projects.service import get_by_external_ref
from tests.imports.test_project_templates import commit, project
from tests.imports.test_project_templates import concrete as concrete
from tests.imports.test_validation import send
from tests.isolation.test_real_sessions import client, headers, login

OPTIONS = [{"code": "A", "label": "A"}, {"code": "B", "label": "B"}]
SECRET = "CF-7F3A"


def define(conn, org, actor, key, field_type="text", **changes):
    return CustomFieldService(conn, Scope(org), actor).create(
        FieldDefinitionCreate.model_validate(
            {
                "document_type": "project",
                "key": key,
                "field_type": field_type,
                "label": key.title(),
                "help_text": "Help.",
            }
            | changes
        )
    )


def standard_fields(conn, org, actor):
    define(conn, org, actor, "region")
    define(conn, org, actor, "capex", "money")
    define(conn, org, actor, "tags", "multi_select", validation={"options": OPTIONS})
    define(conn, org, actor, "flag", "boolean")


async def upload_with(browser, rows, custom):
    """Template columns plus one source header per custom key, each mapped to its target."""
    columns = [column.name for column in REGISTRY["projects"].columns]
    headers_row = [*columns, *(f"src_{key}" for key in custom)]
    output = io.StringIO(newline="")
    csv.writer(output).writerows(
        [headers_row, *[[row.get(c, "") for c in headers_row] for row in rows]]
    )
    response = await browser.post(
        "/api/v1/imports",
        data={"template": "projects"},
        files={"file": ("projects.csv", output.getvalue().encode(), "text/csv")},
        headers=headers(browser, uuid4().hex),
    )
    assert response.status_code == 201, response.text
    id = response.json()["id"]
    mapping = {c: c for c in columns} | {f"custom_fields.{key}": f"src_{key}" for key in custom}
    saved = await send(browser, "PUT", id, "mapping", {"mapping": mapping})
    return id, saved


async def validated(browser, rows, custom):
    id, saved = await upload_with(browser, rows, custom)
    assert saved.status_code == 200, saved.text
    result = await send(browser, "POST", id, "validate")
    assert result.status_code == 200, result.text
    return id, result.json(), (await send(browser, "GET", id, "preview")).json()["rows"]


def with_cells(row, **cells):
    return row | {f"src_{key}": value for key, value in cells.items()}


def test_templates_list_and_mapping_refuse_what_an_import_may_not_write(concrete):
    conn, org, _, actor, _, _ = concrete
    standard_fields(conn, org, actor)
    define(conn, org, actor, "secret", sensitive=True)
    define(conn, org, actor, "walled", read_permission="project.approve")
    total = define(conn, org, actor, "total", "number")
    old = define(conn, org, actor, "old")
    define(conn, org, actor, "qty", "number")
    publish(
        conn,
        Scope(org),
        actor,
        total.id,
        RulePublish(expression={"calc": {"add": [{"field": "qty"}, {"field": "qty"}]}}),
        '"0"',
    )
    CustomFieldService(conn, Scope(org), actor).retire(
        old.id, f'"{CustomFieldService(conn, Scope(org), actor).get(old.id).version}"'
    )

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            listed = (await browser.get("/api/v1/imports/templates")).json()
            by_name = {t["name"]: {c["name"]: c["type"] for c in t["columns"]} for t in listed}
            custom = {n: t for n, t in by_name["projects"].items() if n.startswith("custom_")}
            assert custom == {
                "custom_fields.region": "text",
                "custom_fields.capex": "decimal",
                "custom_fields.tags": "text",
                "custom_fields.flag": "text",
                "custom_fields.qty": "decimal",
            }
            assert not any(
                n.startswith("custom_")
                for name, cols in by_name.items()
                if name != "projects"
                for n in cols
            )
            cases = {
                "total": "field_computed",
                "secret": "field_sensitive",
                "walled": "field_restricted",
                "nope": "unknown_field",
                "old": "unknown_field",
            }
            for key, problem in cases.items():
                id, saved = await upload_with(browser, [project()], ["region"])
                assert saved.status_code == 200
                header = "custom_fields." + key
                mapping = {c.name: c.name for c in REGISTRY["projects"].columns}
                mapping[header] = "src_region"
                refused = await send(browser, "PUT", id, "mapping", {"mapping": mapping})
                assert refused.status_code == 422, (key, refused.text)
                assert refused.json()["errors"][0]["field"] == f"mapping.{header}"
                assert refused.json()["checks"]["problem"] == problem

    asyncio.run(scenario())


def test_cells_are_converted_validated_by_a_rolled_back_save_and_committed(concrete):
    conn, org, _, actor, _, _ = concrete
    standard_fields(conn, org, actor)
    custom = ["region", "capex", "tags", "flag"]
    good = with_cells(project("GOOD"), region="North", capex="1250.00", tags="A; B", flag="TRUE")
    bad = with_cells(project("BAD"), region=SECRET, capex="12.345")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            id, batch, preview = await validated(browser, [good, bad], custom)
            assert [row["action"] for row in preview] == ["create", "error"]
            issue = next(i for i in preview[1]["issues"] if i["column"] == "custom_fields.capex")
            assert issue["code"] == "invalid_decimal"
            assert SECRET not in str(preview)
            with tenant_transaction(conn, Scope(org)):  # the dry run left nothing behind
                assert conn.execute("SELECT count(*) FROM custom_field_value").fetchone() == (0,)
                assert conn.execute(
                    "SELECT count(*) FROM audit_log WHERE action = 'custom_field.values_set'"
                ).fetchone() == (0,)
            report = (await send(browser, "GET", id, "errors.csv")).text
            assert "12.345" in report
            only, _, _ = await validated(browser, [good], custom)
            await commit(browser, only)
            created = get_by_external_ref(conn, Scope(org), "GOOD")
            assert get_values(conn, Scope(org), "project", DocumentKey(created.id)) == {
                "region": "North",
                "capex": {"amount": "1250.00", "currency": "USD"},
                "tags": ["A", "B"],
                "flag": True,
            }

    asyncio.run(scenario())


def test_required_unmapped_update_skip_and_a_rule_published_after_mapping(concrete):
    conn, org, _, actor, _, _ = concrete
    define(conn, org, actor, "region")
    define(conn, org, actor, "needed", required=True)
    define(conn, org, actor, "qty", "number")
    total = define(conn, org, actor, "total", "number")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            _, batch, preview = await validated(browser, [project("R1")], ["region"])
            assert batch["counts"]["error"] == 1
            assert any(i["code"] == "required" for i in preview[0]["issues"])
            first = with_cells(project("R2"), region="one", needed="n")
            id, batch, _ = await validated(browser, [first], ["region", "needed"])
            await commit(browser, id)
            changed = with_cells(project("R2"), region="two", needed="n")
            _, _, preview = await validated(browser, [changed], ["region", "needed"])
            assert preview[0]["action"] == "update"
            same = with_cells(project("R2"), region="one", needed="n")
            _, _, preview = await validated(browser, [same], ["region", "needed"])
            assert preview[0]["action"] == "skip"
            id, saved = await upload_with(
                browser, [with_cells(project("R3"), region="x", needed="n")], ["region", "needed"]
            )
            assert saved.status_code == 200
            # the field becomes rule-driven after the mapping was saved
            mapping = {c.name: c.name for c in REGISTRY["projects"].columns} | {
                "custom_fields.total": "src_region"
            }
            assert (
                await send(browser, "PUT", id, "mapping", {"mapping": mapping})
            ).status_code == 200
            publish(
                conn,
                Scope(org),
                actor,
                total.id,
                RulePublish(expression={"calc": {"add": [{"field": "qty"}, {"field": "qty"}]}}),
                '"0"',
            )
            await send(browser, "POST", id, "validate")
            rows = (await send(browser, "GET", id, "preview")).json()["rows"]
            assert rows[0]["action"] == "error"
            assert any(i["code"] == "field_computed" for i in rows[0]["issues"])

    asyncio.run(scenario())


def test_more_than_500_rows_report_the_same_custom_issues_in_the_async_path(concrete):
    from tests.imports.test_async_import import sliced_clock, tick

    conn, org, _, actor, _, _ = concrete
    define(conn, org, actor, "region", validation={"max_length": 5})
    rows = [with_cells(project(f"P-{n}"), region="ok") for n in range(501)]
    rows[0] = with_cells(rows[0], region="far too long")
    rows[500] = with_cells(rows[500], region="far too long")

    async def scenario():
        async with client(app) as browser:
            await login(browser)
            id, saved = await upload_with(browser, rows, ["region"])
            assert saved.status_code == 200
            assert (await send(browser, "POST", id, "validate")).status_code == 202
            resolver = app.state.authorization_resolver_factory
            for _ in range(2):
                assert tick(concrete, clock=sliced_clock(), resolver=resolver).done == 1
            errors = (await send(browser, "GET", id, "preview?kind=error")).json()["rows"]
            assert len(errors) == 2
            assert all(
                any(i["column"] == "custom_fields.region" for i in r["issues"]) for r in errors
            )

    asyncio.run(scenario())
