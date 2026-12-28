"""D-36 / BUD-007 / FIN-006: manual actuals through real middleware, engine and Postgres."""

import asyncio
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import date
from decimal import Decimal
from hashlib import sha256
from threading import Barrier
from types import SimpleNamespace
from uuid import UUID, uuid4

import psycopg
import pytest

from flo.api.collaboration import get_collaboration_storage
from flo.api.health import app
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.logging import correlation_context
from flo.kernel.multipart import MultipartUpload
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.approvals.service import instances_for
from flo.modules.budget.models import LedgerType
from flo.modules.budget.schemas import ManualActualCreate
from flo.modules.budget.service import (
    InsufficientBudget,
    commit,
    create_manual_actual,
    get_balance,
    post_entry,
    reverse_entry,
)
from flo.modules.collaboration.service import CollaborationService
from flo.modules.identity.service import (
    AuthorizationTarget,
    IdentityAuthorizationService,
    ScopeType,
    role_code,
)
from flo.modules.org.schemas import MasterCreate, OrgUnitCreate, SettingPut
from flo.modules.org.service import OrgService
from flo.modules.projects.schemas import ProjectCreate
from flo.modules.projects.service import ProjectService
from tests.approvals.test_project_wiring import authenticate, publish
from tests.approvals.test_project_wiring import wiring as wiring
from tests.approvals.test_workflow_definitions import definition
from tests.approvals.test_workflow_definitions import workflow_db as workflow_db
from tests.authz.conftest import ROOT, load_migration
from tests.imports.test_upload import MemoryStorage
from tests.isolation.test_real_sessions import client, headers
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import connection_url

PDF = b"%PDF-1.7\nevidence"
DAY = "2026-10-12"
REASON = "Invoice received outside the system"
TABLES = ("manual_actual", "attachment", "attachment_version", "ledger_entry")


@pytest.fixture
def actuals(wiring):
    db, row, approver = wiring
    store = MemoryStorage()
    app.dependency_overrides[get_collaboration_storage] = lambda: store
    db[0].execute("UPDATE project SET status='active' WHERE id=%s", (row.id,))
    return wiring


def rows(db, sql, *args):
    return db[0].execute(sql, args).fetchall()


def counts(db):
    return [rows(db, f"SELECT count(*) FROM {table}")[0][0] for table in TABLES]


def balance(db, project_id):
    return get_balance(db[0], Scope(db[1]), project_id)


def fund(db, project, amount):
    post_entry(
        db[0],
        Scope(db[1]),
        project_id=project.id,
        entry_type=LedgerType.ALLOCATION,
        amount=Decimal(amount),
        currency=project.currency,
        source_type="system",
        source_id=None,
        effective_date=date.fromisoformat(DAY),
        actor_id=db[3],
        department_code=project.department_code,
        ledger_account_code=project.ledger_account_code,
        idempotency_key=uuid4().hex,
    )


def committed(db, project, amount, department="D", account="L"):
    return commit(
        db[0],
        Scope(db[1]),
        project_id=project.id,
        amount=Decimal(amount),
        currency=project.currency,
        source_type="system",
        source_id=None,
        effective_date=date.fromisoformat(DAY),
        actor_id=db[3],
        department_code=department,
        ledger_account_code=account,
        idempotency_key=uuid4().hex,
    )


def setting(db, key, value):
    OrgService(db[0], Scope(db[1]), db[3]).set_setting(key, SettingPut(value=value))


def body(**changes):
    return {"amount": "60", "currency": "USD", "effective_date": DAY, "reason": REASON} | changes


def call(wiring, method, url, email="admin@example.test", key=None, times=1, **kwargs):
    async def run():
        async with client(app) as browser:
            await authenticate(wiring, browser, email=email)
            key_ = key or uuid4().hex
            extra = kwargs.pop("content_type", None)
            result = []
            for _ in range(times):
                sent = headers(browser, key_) | ({"Content-Type": extra} if extra else {})
                result.append(await browser.request(method, url, headers=sent, **kwargs))
            return result[0] if times == 1 else result

    return asyncio.run(run())


def create(wiring, project_id=None, file=("invoice.pdf", PDF), payload=None, **changes):
    options = {k: changes.pop(k) for k in ("email", "key", "times") if k in changes}
    files = {"file": (file[0], file[1], "application/octet-stream")} if file else {"x": ("x", b"")}
    return call(
        wiring,
        "POST",
        f"/api/v1/projects/{project_id or wiring[1].id}/budget/actuals",
        files=files,
        data={"payload": payload if payload is not None else json.dumps(body(**changes))},
        content_type="multipart/form-data; boundary=manual-actual-test",
        **options,
    )


def problem(response, status, label=None):
    assert response.status_code == status, response.text
    if label:
        assert response.json()["checks"]["problem"] == label, response.text


def test_direct_post_writes_ledger_evidence_and_audit(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    response = create(actuals, reason=f"   {REASON}   ")
    assert response.status_code == 201, response.text
    row = response.json()
    assert (row["status"], row["reason"]) == ("posted", REASON)
    assert rows(
        db,
        "SELECT id,entry_type,source_type,source_id::text,reason,idempotency_key "
        "FROM ledger_entry WHERE entry_type='actual'",
    ) == [(row["ledger_entry_id"], "actual", "manual", row["id"], REASON, f"ma:{row['id']}")]
    state = balance(db, project.id)
    assert (state.actual, state.available) == (Decimal(60), Decimal(40))
    assert rows(
        db,
        "SELECT a.id::text,v.sha256 FROM attachment a JOIN attachment_version v "
        "ON v.attachment_id=a.id WHERE a.document_type='manual_actual' AND a.document_id=%s",
        row["id"],
    ) == [(row["evidence_attachment_id"], sha256(PDF).hexdigest())]
    actions = {r[0] for r in rows(db, "SELECT action FROM audit_log")}
    assert {
        "manual_actual.create",
        "manual_actual.status",
        "ledger.post",
        "attachment.upload",
    } <= actions
    read = call(actuals, "GET", f"/api/v1/budget/manual-actuals/{row['id']}")
    assert read.status_code == 200 and read.json() == row


@pytest.mark.parametrize("negative_allowed", [False, True])
def test_over_budget_is_refused_and_writes_nothing(actuals, negative_allowed):
    db, project, _ = actuals
    fund(db, project, "40")
    setting(db, "allow_negative_budget", negative_allowed)
    before = counts(db)
    response = create(actuals, amount="41")
    assert response.status_code == 409, response.text
    assert response.json()["checks"]["problem"] == "insufficient_budget"
    assert counts(db) == before


def attach_with(conn, scope, actor, data=PDF, gate=None):
    store = MemoryStorage()
    upload = MultipartUpload("e.pdf", "application/pdf", data, sha256(data).hexdigest(), {})

    def attach(id):
        service = CollaborationService(conn, scope, actor, store)
        result = service.upload(SimpleNamespace(), "manual_actual", id, upload)
        if gate:
            gate.wait(timeout=10)
        return result

    return attach


def direct(conn, db, project, key, gate=None, data=PDF, **changes):
    scope = Scope(db[1])
    return create_manual_actual(
        conn,
        scope,
        project.id,
        ManualActualCreate(**body(**changes)),
        db[3],
        key,
        sha256(data).hexdigest(),
        attach_with(conn, scope, db[3], data, gate),
    )


@pytest.fixture
def no_request(monkeypatch):
    # Service-level calls have no HTTP request; the route tests cover the authorization.
    monkeypatch.setattr(CollaborationService, "authorize", lambda *a, **k: None)


def test_two_concurrent_actuals_cannot_overspend(actuals, no_request, monkeypatch):
    db, project, _ = actuals
    # The per-organization plan lock would serialize the two uploads and hide the balance lock
    # under test (and the barrier inside the upload would never fill).
    monkeypatch.setattr("flo.modules.collaboration.service.assert_within", lambda *a, **k: None)
    fund(db, project, "100")
    gate = Barrier(2)

    def attempt(key):
        with psycopg.connect(connection_url(db[0])) as conn, correlation_context("actual-race"):
            try:
                result = direct(conn, db, project, key, gate=gate).status
                conn.commit()
                return result
            except InsufficientBudget:
                conn.rollback()
                return "insufficient"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(attempt, ["one", "two"]))
    assert results == ["insufficient", "posted"]
    assert balance(db, project.id).actual == Decimal(60)
    assert rows(db, "SELECT count(*) FROM manual_actual") == [(1,)]


def test_commitment_conversion(actuals):
    db, project, _ = actuals
    org = OrgService(db[0], Scope(db[1]), db[3])
    for kind, code, attributes in [
        ("department", "D2", {}),
        ("ledger_account", "L2", {"account_type": "expense"}),
    ]:
        org.create_master(
            kind,
            MasterCreate(
                code=code, name=code, effective_from=date(2000, 1, 1), attributes=attributes
            ),
        )
    fund(db, project, "100")
    held = committed(db, project, "100", "D2", "L2")
    assert balance(db, project.id).available == 0
    response = create(actuals, commitment_entry_id=held.id)
    assert response.status_code == 201 and response.json()["status"] == "posted", response.text
    state = balance(db, project.id)
    assert (state.committed, state.actual, state.available) == (40, 60, 0)
    assert rows(db, "SELECT reason FROM ledger_entry WHERE entry_type='release'") == [
        ("Consumed by actual",)
    ]
    assert rows(
        db,
        "SELECT department_code,ledger_account_code FROM ledger_entry WHERE entry_type='actual'",
    ) == [("D2", "L2")]
    problem(
        create(actuals, amount="50", commitment_entry_id=held.id), 409, "release_exceeds_commitment"
    )
    other = ProjectService(db[0], Scope(db[1]), db[3]).create(
        ProjectCreate(
            bu_id=project.bu_id,
            name="Other",
            department_code="D",
            ledger_account_code="L",
            currency="USD",
            sponsor_ids=[db[3]],
        )
    )
    before = counts(db)
    assert create(actuals, other.id, commitment_entry_id=held.id).status_code == 404
    assert create(actuals, commitment_entry_id=999_999).status_code == 404
    allocation = rows(db, "SELECT id FROM ledger_entry WHERE entry_type='allocation'")[0][0]
    assert create(actuals, commitment_entry_id=allocation).status_code == 422
    assert counts(db) == before
    # Available forced negative by reversing the allocation: the conversion still posts.
    setting(db, "allow_negative_budget", True)
    reverse_entry(
        db[0],
        Scope(db[1]),
        entry_id=allocation,
        actor_id=db[3],
        effective_date=date.fromisoformat(DAY),
        reason="Funding withdrawn",
        idempotency_key=uuid4().hex,
    )
    assert balance(db, project.id).available < 0
    response = create(actuals, amount="10", commitment_entry_id=held.id)
    assert response.status_code == 201 and response.json()["status"] == "posted", response.text


def test_evidence_is_always_required_and_valid_input_only(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    before = counts(db)
    missing = create(actuals, file=None)
    assert missing.status_code == 422 and "file" in missing.text, missing.text
    problem(create(actuals, file=("tool.exe", b"MZ\x90\x00")), 422, "unsupported_file")
    for changes in (
        {"amount": "0"},
        {"amount": "-1"},
        {"amount": "0.001"},
        {"amount": 60},
        {"reason": "  short       "},
        {"reason": "x" * 501},
        {"currency": "usd"},
        {"extra": 1},
    ):
        refused = create(actuals, **changes)
        assert refused.status_code == 422, (changes, refused.text)
    assert create(actuals, payload="not json").status_code == 422
    problem(create(actuals, currency="EUR"), 422, "currency_mismatch")
    assert create(actuals, key="ma:x").status_code == 422
    assert counts(db) == before


def test_database_refuses_a_manual_actual_without_evidence(actuals):
    db, project, _ = actuals
    with pytest.raises(psycopg.errors.CheckViolation, match="manual_actual_evidence_required"):
        with tenant_transaction(db[0], Scope(db[1])):
            db[0].execute(
                "INSERT INTO manual_actual(id,org_id,project_id,amount,currency,effective_date,"
                "reason,status,requested_by,idempotency_key) VALUES"
                "(%s,%s,%s,1,'USD',%s,%s,'pending_approval',%s,'raw')",
                (uuid4(), db[1], project.id, DAY, REASON, db[3]),
            )
    assert rows(db, "SELECT count(*) FROM manual_actual") == [(0,)]


def test_evidence_is_sealed_after_creation(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    row = create(actuals).json()
    upload = {"files": {"file": ("more.pdf", PDF, "application/pdf")}}
    kind = {"content_type": "multipart/form-data; boundary=manual-actual-test"}
    base = f"/api/v1/documents/manual_actual/{row['id']}/attachments"
    attachment = f"/api/v1/attachments/{row['evidence_attachment_id']}"
    before = counts(db)
    problem(call(actuals, "POST", base, **upload, **kind), 409, "evidence_sealed")
    problem(
        call(actuals, "POST", attachment + "/versions", **upload, **kind), 409, "evidence_sealed"
    )
    problem(call(actuals, "DELETE", attachment), 409, "evidence_sealed")
    assert counts(db) == before
    assert call(actuals, "GET", base).status_code == 200
    assert call(actuals, "GET", attachment + "/content").content == PDF


def test_idempotency_replays_and_refuses_changed_content(actuals, no_request):
    db, project, _ = actuals
    fund(db, project, "100")
    first, second = create(actuals, amount="10", key="replay-one", times=2)
    assert first.status_code == second.status_code == 201, first.text
    assert first.json() == second.json()
    assert rows(db, "SELECT count(*) FROM manual_actual") == [(1,)]
    assert rows(db, "SELECT count(*) FROM ledger_entry WHERE entry_type='actual'") == [(1,)]
    # Past the middleware record's life the row itself answers.
    original = direct(db[0], db, project, "service-key", amount="10")
    before = counts(db)
    assert direct(db[0], db, project, "service-key", amount="10.00") == original
    for changes in ({"amount": "11"}, {"data": PDF + b"x"}, {"reason": REASON + " again"}):
        with pytest.raises(ProblemError) as caught:
            direct(db[0], db, project, "service-key", **({"amount": "10"} | changes))
        assert caught.value.code == ErrorCode.IDEMPOTENCY_KEY_REUSED
    assert counts(db) == before


def test_pre_base_currency_project_takes_its_own_currency(actuals):
    db, project, _ = actuals
    db[0].execute("UPDATE organization SET base_currency='EUR' WHERE id=%s", (db[1],))
    old = ProjectService(db[0], Scope(db[1]), db[3]).create(
        ProjectCreate(
            bu_id=project.bu_id,
            name="Pre D-22",
            department_code="D",
            ledger_account_code="L",
            currency="EUR",
            sponsor_ids=[db[3]],
        )
    )
    db[0].execute("UPDATE organization SET base_currency='USD' WHERE id=%s", (db[1],))
    db[0].execute("UPDATE project SET status='active' WHERE id=%s", (old.id,))
    fund(db, old, "100")
    problem(create(actuals, old.id), 422, "currency_mismatch")
    response = create(actuals, old.id, currency="EUR")
    assert response.status_code == 201 and response.json()["currency"] == "EUR", response.text


def decide(wiring, id, outcome="approve", email="approver@example.test", **extra):
    db = wiring[0]
    current = instances_for(db[0], Scope(db[1]), "manual_actual", UUID(id))[-1]
    if outcome == "withdraw":
        path, sent = f"instances/{current.id}/withdraw", {}
    else:
        path = f"tasks/{current.tasks[0].id}/decisions"
        sent = {"outcome": outcome, "document_version": 1} | extra
    return call(wiring, "POST", "/api/v1/approvals/" + path, email=email, json=sent)


def pending(wiring, **changes):
    response = create(wiring, **changes)
    assert response.status_code == 201, response.text
    assert response.json()["status"] == "pending_approval"
    return response.json()["id"]


def status(db, id):
    return rows(db, "SELECT status,ledger_entry_id FROM manual_actual WHERE id=%s", id)[0]


def test_approval_without_a_workflow_writes_nothing(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    setting(db, "budget.actual_approval_required", True)
    before = counts(db)
    problem(create(actuals), 409, "workflow_not_set_up")
    assert counts(db) == before


def test_pending_actual_posts_only_on_approval(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    setting(db, "budget.actual_approval_required", True)
    publish(actuals, "manual_actual")
    before = counts(db)
    assert create(actuals, amount="101").status_code == 409
    assert counts(db) == before
    id = pending(actuals)
    assert status(db, id) == ("pending_approval", None)
    assert balance(db, project.id).available == 100
    # Separation of duty: the requester is not an eligible approver.
    assert decide(actuals, id, email="admin@example.test").status_code in (403, 409)
    assert decide(actuals, id).status_code == 200
    state, entry = status(db, id)
    assert state == "posted" and entry is not None
    assert balance(db, project.id).actual == 60
    for outcome, extra, expected in (
        ("reject", {"reject_mode": "permanent", "comment": "No"}, "rejected"),
        ("return", {"comment": "Redo"}, "rejected"),
        ("withdraw", {}, "withdrawn"),
    ):
        id = pending(actuals, amount="1")
        email = "admin@example.test" if outcome == "withdraw" else "approver@example.test"
        response = decide(actuals, id, outcome, email=email, **extra)
        assert response.status_code == 200, response.text
        assert status(db, id) == (expected, None)
    assert balance(db, project.id).actual == 60


def test_approval_after_the_budget_was_spent_fails_and_stays_pending(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    setting(db, "budget.actual_approval_required", True)
    publish(actuals, "manual_actual")
    id = pending(actuals)
    committed(db, project, "50")
    response = decide(actuals, id)
    assert response.status_code == 409, response.text
    assert response.json()["checks"]["problem"] == "insufficient_budget"
    assert status(db, id) == ("pending_approval", None)


def test_auto_approving_route_posts_inside_the_request(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    setting(db, "budget.actual_approval_required", True)
    publish(actuals, "manual_actual", empty=True)
    response = create(actuals)
    assert response.status_code == 201 and response.json()["status"] == "posted", response.text
    assert balance(db, project.id).actual == 60


def test_setting_is_boolean_and_organization_only(actuals):
    db, project, _ = actuals
    service = OrgService(db[0], Scope(db[1]), db[3])
    key = "budget.actual_approval_required"
    for sent in (SettingPut(value=True, unit_id=project.bu_id), SettingPut(value="true")):
        with pytest.raises(ProblemError) as caught:
            service.set_setting(key, sent)
        assert caught.value.code == ErrorCode.VALIDATION_FAILED


def member(db, email, role, target):
    user = uuid4()
    db[0].execute(
        "INSERT INTO identity(id,email,password_hash) SELECT %s,%s,password_hash "
        "FROM identity WHERE id=%s",
        (user, email, db[3]),
    )
    db[0].execute(
        "INSERT INTO identity_membership(identity_id,org_id) VALUES(%s,%s)", (user, db[1])
    )
    auth = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    auth.grant_role(user, auth.seed_baseline_roles()[role_code(role)].id, target)
    return email


@pytest.mark.parametrize(
    ("role", "expected", "read"),
    [
        ("budget-finance-user", 201, 200),
        ("organization-administrator", 201, 200),
        ("project-manager", 403, 200),
        ("project-administrator", 403, None),
        ("purchasing-user", 403, None),
        ("auditor", 403, 200),
    ],
)
def test_authorization_per_role(actuals, role, expected, read):
    db, project, _ = actuals
    fund(db, project, "200")
    existing = create(actuals).json()["id"]
    target = AuthorizationTarget(ScopeType.PROJECT, project.id)
    email = member(db, "role@example.test", role, target)
    response = create(actuals, email=email)
    assert response.status_code == expected, response.text
    answer = call(actuals, "GET", f"/api/v1/budget/manual-actuals/{existing}", email=email)
    held = {
        r[0]
        for r in rows(
            db,
            "SELECT rp.permission_code FROM role_permission rp JOIN role r ON r.id=rp.role_id "
            "WHERE r.org_id=%s AND r.code=%s",
            db[1],
            role,
        )
    }
    assert answer.status_code == (read or (200 if "ledger.read" in held else 403)), answer.text
    assert ("budget.actual.post" in held) == (expected == 201)


def test_no_grant_covering_the_project_is_concealed(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    existing = create(actuals).json()["id"]
    other = OrgService(db[0], Scope(db[1]), db[3]).create_unit(
        OrgUnitCreate(code="ELSE", name="Elsewhere", kind="bu")
    )
    email = member(
        db, "else@example.test", "budget-finance-user", AuthorizationTarget(ScopeType.BU, other.id)
    )
    assert create(actuals, email=email).status_code == 404
    url = f"/api/v1/budget/manual-actuals/{existing}"
    assert call(actuals, "GET", url, email=email).status_code == 404


def test_manual_actual_routes_conceal_foreign_tenants(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    existing = create(actuals).json()["id"]
    before = counts(db)
    outsider = "second@example.test"
    assert create(actuals, email=outsider).status_code == 404
    for url in (
        f"/api/v1/budget/manual-actuals/{existing}",
        f"/api/v1/documents/manual_actual/{existing}/attachments",
    ):
        assert call(actuals, "GET", url, email=outsider).status_code == 404
    assert counts(db) == before


def test_migration_round_trip_keeps_workflows_and_refuses_while_one_exists(workflow_db):
    db = workflow_db
    migration = load_migration(ROOT / "migrations/20261203_0118_manual_actuals.py", "actuals_rt")
    kept = definition(db)
    migration.downgrade(db[0])
    migration.upgrade(db[0])
    assert rows(db, "SELECT id FROM workflow_definition") == [(kept.id,)]
    definition(db, document_type="manual_actual")
    with pytest.raises(psycopg.errors.CheckViolation), db[0].transaction():
        migration.downgrade(db[0])
    assert rows(db, "SELECT count(*) FROM workflow_definition") == [(2,)]


def test_permission_migration_backfills_exactly_the_two_roles(workflow_db):
    db = workflow_db
    migration = load_migration(
        ROOT / "migrations/20261203_0117_manual_actual_permissions.py", "actual_permission_rt"
    )

    def holders():
        return rows(
            db,
            "SELECT rp.org_id,r.code FROM role_permission rp JOIN role r ON r.id=rp.role_id "
            "WHERE rp.permission_code='budget.actual.post' ORDER BY 1,2",
        )

    for org in db[1:3]:
        IdentityAuthorizationService(db[0], Scope(org), db[3]).seed_baseline_roles()
    expected = sorted(
        (org, code)
        for org in db[1:3]
        for code in ("budget-finance-user", "organization-administrator")
    )
    assert holders() == expected
    migration.downgrade(db[0])
    assert holders() == []
    assert rows(db, "SELECT count(*) FROM permission WHERE code='budget.actual.post'") == [(0,)]
    migration.upgrade(db[0])
    assert holders() == expected


# --- E14-S11: reversal (D-42) ---------------------------------------------------------------

RE = "Invoice booked to the wrong project"


def reverse(wiring, id, key=None, times=1, email="admin@example.test", **changes):
    sent = {"effective_date": DAY, "reason": RE} | changes
    return call(
        wiring,
        "POST",
        f"/api/v1/budget/manual-actuals/{id}/reversal",
        email=email,
        key=key,
        times=times,
        json=sent,
    )


def figures(db, project_id):
    s = balance(db, project_id)
    return (s.allocated, s.reserved, s.committed, s.actual, s.available)


def convert(actuals):
    """Fund 100, commit 100, post 60 against the commitment; returns (id, commitment id)."""
    db, project, _ = actuals
    fund(db, project, "100")
    held = committed(db, project, "100")
    response = create(actuals, commitment_entry_id=held.id)
    assert response.status_code == 201, response.text
    return response.json()["id"], held.id


def test_reversal_of_a_direct_actual_restores_every_figure(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    before = figures(db, project.id)
    id = create(actuals).json()["id"]
    response = reverse(actuals, id, effective_date="2026-10-20")
    assert response.status_code == 201, response.text
    row = response.json()
    assert row["status"] == "reversed" and row["reversal_reason"] == RE
    assert row["reversed_by"] is not None and row["reversed_at"] is not None
    assert figures(db, project.id) == before
    assert rows(
        db,
        "SELECT id,reverses_entry_id,amount,bucket,effective_date,source_type,source_id::text "
        "FROM ledger_entry WHERE entry_type='reversal'",
    ) == [
        (
            row["reversal_entry_id"],
            row["ledger_entry_id"],
            Decimal(-60),
            "actual",
            date(2026, 10, 20),
            "manual",
            id,
        )
    ]


def test_reversal_of_a_conversion_restores_the_commitment(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    before = figures(db, project.id)
    held = committed(db, project, "100")
    mid = figures(db, project.id)
    id = create(actuals, commitment_entry_id=held.id).json()["id"]
    assert figures(db, project.id) != mid
    assert reverse(actuals, id).status_code == 201
    assert figures(db, project.id) == mid
    assert balance(db, project.id).available == before[4] - 100
    assert rows(
        db, "SELECT remaining FROM commitment_remaining WHERE commitment_entry_id=%s", held.id
    ) == [(Decimal(100),)]
    assert rows(
        db,
        "SELECT o.entry_type FROM ledger_entry r JOIN ledger_entry o ON o.id=r.reverses_entry_id "
        "WHERE r.entry_type='reversal' ORDER BY o.id",
    ) == [("release",), ("actual",)]


def test_restore_is_not_refused_when_available_is_negative(actuals):
    db, project, _ = actuals
    id, _ = convert(actuals)
    setting(db, "allow_negative_budget", True)
    allocation = rows(db, "SELECT id FROM ledger_entry WHERE entry_type='allocation'")[0][0]
    reverse_entry(
        db[0],
        Scope(db[1]),
        entry_id=allocation,
        actor_id=db[3],
        effective_date=date.fromisoformat(DAY),
        reason="Funding withdrawn",
        idempotency_key=uuid4().hex,
    )
    setting(db, "allow_negative_budget", False)
    assert balance(db, project.id).available < 0
    before = balance(db, project.id)
    assert reverse(actuals, id).status_code == 201
    after = balance(db, project.id)
    assert (after.committed - before.committed, after.actual - before.actual) == (60, -60)
    assert (after.allocated, after.reserved, after.available) == (
        before.allocated,
        before.reserved,
        before.available,
    )


def test_restore_after_the_commitment_was_released(actuals):
    from flo.modules.budget.service import release_commitment

    db, project, _ = actuals
    id, held = convert(actuals)
    release_commitment(
        db[0],
        Scope(db[1]),
        commitment_entry_id=held,
        amount=None,
        actor_id=db[3],
        reason="Order closed",
        idempotency_key=uuid4().hex,
    )
    assert reverse(actuals, id).status_code == 201
    assert rows(
        db, "SELECT remaining FROM commitment_remaining WHERE commitment_entry_id=%s", held
    ) == [(Decimal(60),)]


def test_reversal_needs_no_approval(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    setting(db, "budget.actual_approval_required", True)
    publish(actuals, "manual_actual")
    instances = rows(db, "SELECT count(*) FROM approval_instance")
    assert reverse(actuals, id).status_code == 201
    assert rows(db, "SELECT count(*) FROM approval_instance") == instances


def test_only_a_posted_actual_reverses(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    setting(db, "budget.actual_approval_required", True)
    publish(actuals, "manual_actual")
    waiting = pending(actuals)
    rejected = pending(actuals, amount="1")
    decide(actuals, rejected, "reject", reject_mode="permanent", comment="No")
    withdrawn = pending(actuals, amount="2")
    decide(actuals, withdrawn, "withdraw", email="admin@example.test")
    before = counts(db)
    for id in (waiting, rejected, withdrawn):
        problem(reverse(actuals, id), 409, "manual_actual_not_posted")
    assert counts(db) == before
    assert len(rows(db, "SELECT 1 FROM ledger_entry WHERE entry_type='reversal'")) == 0


def test_second_reversal_conflicts_and_the_same_key_replays(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    first = reverse(actuals, id)
    assert first.status_code == 201
    before = counts(db)
    problem(reverse(actuals, id), 409, "manual_actual_reversed")
    assert counts(db) == before
    other = create(actuals).json()["id"]
    both = reverse(actuals, other, key="same-key", times=2)
    assert [r.status_code for r in both] == [201, 201] and both[0].json() == both[1].json()
    assert len(rows(db, "SELECT 1 FROM ledger_entry WHERE entry_type='reversal'")) == 2


def test_two_concurrent_reversals_one_wins(actuals, no_request):
    from flo.modules.budget.actuals import reverse_manual_actual
    from flo.modules.budget.schemas import ManualActualReverse

    db, project, _ = actuals
    id = UUID(convert(actuals)[0])
    db[0].commit()
    gate = Barrier(2)

    def attempt(_):
        with psycopg.connect(connection_url(db[0])) as conn, correlation_context("reverse-race"):
            gate.wait(timeout=10)
            try:
                reverse_manual_actual(
                    conn,
                    Scope(db[1]),
                    id,
                    ManualActualReverse(effective_date=DAY, reason=RE),
                    db[3],
                    lambda *_: False,
                )
                conn.commit()
                return "reversed"
            except ProblemError as exc:
                conn.rollback()
                return exc.checks["problem"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = sorted(pool.map(attempt, [1, 2]))
    assert results == ["manual_actual_reversed", "reversed"]
    assert len(rows(db, "SELECT 1 FROM ledger_entry WHERE entry_type='reversal'")) == 2


def test_closed_period_refuses_the_reversal(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    before = counts(db)
    with tenant_transaction(db[0], Scope(db[1])):
        db[0].execute("SELECT set_config('app.fiscal_actor', %s, true)", (str(db[3]),))
        db[0].execute("UPDATE fiscal_period SET status='closed'")
    problem(reverse(actuals, id), 409, "period_closed")
    assert counts(db) == before
    assert rows(db, "SELECT status FROM manual_actual") == [("posted",)]


def test_closed_project_can_still_be_corrected(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    db[0].execute("UPDATE project SET status='completed' WHERE id=%s", (project.id,))
    assert reverse(actuals, id).status_code == 201


@pytest.mark.parametrize(
    "changes",
    [{"reason": "too short"}, {"reason": "x" * 501}, {"extra": 1}, {"effective_date": None}],
)
def test_reversal_validation(actuals, changes):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    before = counts(db)
    sent = {"effective_date": DAY, "reason": RE} | changes
    sent = {k: v for k, v in sent.items() if v is not None}
    response = call(actuals, "POST", f"/api/v1/budget/manual-actuals/{id}/reversal", json=sent)
    assert response.status_code == 422, response.text
    assert counts(db) == before


@pytest.mark.parametrize(
    ("role", "expected"),
    [
        ("budget-finance-user", 201),
        ("organization-administrator", 201),
        ("project-manager", 403),
        ("project-administrator", 403),
        ("purchasing-user", 403),
        ("auditor", 403),
    ],
)
def test_reversal_authorization_per_role(actuals, role, expected):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    target = AuthorizationTarget(ScopeType.PROJECT, project.id)
    email = member(db, "role@example.test", role, target)
    response = reverse(actuals, id, email=email)
    assert response.status_code == expected, response.text
    held = {
        r[0]
        for r in rows(
            db,
            "SELECT rp.permission_code FROM role_permission rp JOIN role r ON r.id=rp.role_id "
            "WHERE r.org_id=%s AND r.code=%s",
            db[1],
            role,
        )
    }
    assert ("budget.actual.post" in held) == (response.status_code == 201)


def test_reversal_without_a_covering_grant_is_concealed(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    other = OrgService(db[0], Scope(db[1]), db[3]).create_unit(
        OrgUnitCreate(code="ELSE", name="Elsewhere", kind="bu")
    )
    email = member(
        db, "else@example.test", "budget-finance-user", AuthorizationTarget(ScopeType.BU, other.id)
    )
    assert reverse(actuals, id, email=email).status_code == 404


def test_reversal_conceals_foreign_tenants(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    before = counts(db)
    assert reverse(actuals, id, email="second@example.test").status_code == 404
    assert reverse(actuals, uuid4()).status_code == 404
    assert counts(db) == before


def test_reversal_audit(actuals):
    db, project, _ = actuals
    id, _ = convert(actuals)
    posts = rows(db, "SELECT count(*) FROM audit_log WHERE action='ledger.post'")[0][0]
    row = reverse(actuals, id).json()
    release = rows(db, "SELECT id FROM ledger_entry WHERE idempotency_key=%s", f"ma:{id}:restore")
    audit = rows(
        db,
        "SELECT before,after FROM audit_log WHERE action='manual_actual.reverse' AND target_id=%s",
        UUID(id),
    )
    assert len(audit) == 1
    assert audit[0][0] == {"status": "posted"}
    assert audit[0][1] == {
        "status": "reversed",
        "reversal_entry_id": row["reversal_entry_id"],
        "restored_release_entry_id": release[0][0],
        "order_cancelled": False,
        "effective_date": DAY,
    }
    assert rows(db, "SELECT count(*) FROM audit_log WHERE action='ledger.post'") == [(posts + 2,)]


def test_reversal_shape_check_refuses_partial_metadata(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    id = create(actuals).json()["id"]
    for sql in (
        "UPDATE manual_actual SET status='reversed'",
        "UPDATE manual_actual SET reversal_reason='long enough reason'",
    ):
        with pytest.raises(psycopg.errors.CheckViolation), db[0].transaction():
            db[0].execute(sql)
    assert rows(db, "SELECT status FROM manual_actual WHERE id=%s", id) == [("posted",)]


def test_reversal_migration_round_trip(workflow_db):
    db = workflow_db
    migration = load_migration(
        ROOT / "migrations/20261203_0122_manual_actual_reversal.py", "actual_reversal_rt"
    )
    cols = "SELECT column_name FROM information_schema.columns WHERE table_name='manual_actual'"
    assert "reversal_entry_id" in {r[0] for r in rows(db, cols)}
    migration.downgrade(db[0])
    assert "reversal_entry_id" not in {r[0] for r in rows(db, cols)}
    migration.upgrade(db[0])
    assert "reversal_entry_id" in {r[0] for r in rows(db, cols)}


def test_reversal_migration_keeps_posted_rows_and_refuses_while_reversed(actuals):
    db, project, _ = actuals
    fund(db, project, "100")
    posted = create(actuals).json()
    done = create(actuals, amount="5").json()
    assert reverse(actuals, done["id"]).status_code == 201
    db[0].commit()
    migration = load_migration(
        ROOT / "migrations/20261203_0122_manual_actual_reversal.py", "actual_reversal_down"
    )
    with pytest.raises(psycopg.errors.CheckViolation), db[0].transaction():
        migration.downgrade(db[0])
    assert rows(db, "SELECT status FROM manual_actual WHERE id=%s", posted["id"]) == [("posted",)]
