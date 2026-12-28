"""Release and re-reserve when a code changes (E30-S02, P1-P7)."""

from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier
from time import monotonic, sleep
from uuid import uuid4

import psycopg
import pytest

from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity import IdentityId
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from flo.modules.approvals.schemas import CodeSubstitutions, DecisionWrite
from flo.modules.approvals.service import decide, get_instance, inbox
from flo.modules.budget.service import commit, lock_balance
from flo.modules.identity.service import (
    AuthorizationResolver,
    AuthorizationTarget,
    IdentityAuthorizationService,
)
from flo.modules.org.service import today
from flo.modules.requisitions import amendments, codes
from flo.modules.requisitions.funding import reduce_to
from flo.modules.requisitions.lifecycle import rereserve, transition
from flo.modules.requisitions.revisions import change_set
from flo.modules.requisitions.schemas import (
    AmendmentHeaderPut,
    AmendmentPut,
    AmendmentSubmit,
    ReplacementLine,
    RequisitionTransitionCreate,
)
from tests.approvals.test_engine import graph
from tests.approvals.test_workflow_definitions import draft, svc
from tests.requisitions.test_amendments import opened, submit
from tests.requisitions.test_approval_effects import (
    approve,
    drift,
    reviewer,
    standalone,
    state,
)
from tests.requisitions.test_expired_codes import add_code, approved_expired, expire, pending
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import connection_url
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db
from tests.requisitions.test_lifecycle import lifecycle_db as lifecycle_db
from tests.requisitions.test_lifecycle import sql
from tests.requisitions.test_lines import BODY, service
from tests.requisitions.test_lines import lines_db as lines_db


def max_entry(db):
    return sql(db, "SELECT COALESCE(max(id),0) FROM ledger_entry")[0][0]


def new_entries(db, after):
    return sql(
        db,
        "SELECT entry_type,amount,department_code,ledger_account_code FROM ledger_entry "
        "WHERE id>%s ORDER BY id",
        (after,),
    )


def balances(db):
    return sql(
        db,
        "SELECT project_id,allocated,reserved,committed,actual FROM project_balance "
        "ORDER BY project_id",
    )


def sub_codes(db, id):
    return sql(
        db,
        "SELECT department_code,ledger_account_code FROM project "
        "WHERE generated_by_requisition_id=%s",
        (id,),
    )[0]


def held_project(db, id):
    return sql(
        db,
        "SELECT e.project_id,e.id,e.department_code,e.ledger_account_code FROM requisition r "
        "JOIN ledger_entry e ON e.id=r.reservation_entry_id WHERE r.id=%s",
        (id,),
    )[0]


def substitute(db, id, **wanted):
    codes.substitute_requisition(db[0], Scope(db[1]), db[3], id, wanted, "Retired")


def approved(db):
    p, row = pending(db)
    approve(db, row)
    return p, state(db, row.id)


def decide_step(db, row, user, **kwargs):
    current = state(db, row.id)
    task = get_instance(db[0], Scope(db[1]), current.approval.instance_id).tasks[-1]
    decide(
        db[0],
        Scope(db[1]),
        task_id=task.id,
        actor_id=user,
        body=DecisionWrite(document_version=current.version, **kwargs),
    )


def second_reviewer(db):
    auth = IdentityAuthorizationService(db[0], Scope(db[1]), db[3])
    role = sql(db, "SELECT id FROM role WHERE code='approver'")[0][0]
    user = IdentityId(uuid4())
    db[0].execute(
        "INSERT INTO identity(id,email,password_hash) VALUES(%s,%s,%s)",
        (user, f"{user}@example.test", "$argon2id$test-placeholder"),
    )
    db[0].execute(
        "INSERT INTO identity_membership(identity_id,org_id) VALUES(%s,%s)", (user, db[1])
    )
    auth.grant_role(user, role, AuthorizationTarget.organization(db[1]))
    return user


@pytest.mark.parametrize("step", ["first", "last"])
def test_substitution_at_either_approval_step_moves_the_reservation_once(lifecycle_db, step):
    db, _ = lifecycle_db
    b, c = reviewer(db), second_reviewer(db)
    flow = graph(two=True)
    flow["nodes"][1]["approvers"] = {"type": "users", "user_ids": [str(b)]}
    flow["nodes"][2]["approvers"] = {"type": "users", "user_ids": [str(c)]}
    [(workflow,)] = sql(db, "SELECT id FROM workflow_definition WHERE document_type='requisition'")
    draft(db, svc(db).get(workflow), flow)
    svc(db).publish(workflow, 2, True)
    p, row = pending(db)
    expire(db, "ledger_account", "L")
    add_code(db, "ledger_account", "L2")
    fix = {"substitutions": CodeSubstitutions(ledger_account_code="L2")}
    before, start = balances(db), max_entry(db)
    if step == "first":
        decide_step(db, row, b, outcome="approve", **fix)
        assert balances(db) == before
        assert new_entries(db, start) == [
            ("release", Decimal("-60.0000"), "D", "L"),
            ("reservation", Decimal("60.0000"), "D", "L2"),
        ]
        decide_step(db, row, c, outcome="approve")
    else:
        # The first step needs a usable code too; a second expiry hits the last one.
        decide_step(db, row, b, outcome="approve", **fix)
        add_code(db, "ledger_account", "L3")
        expire(db, "ledger_account", "L2")
        start = max_entry(db)
        decide_step(
            db,
            row,
            c,
            outcome="approve",
            substitutions=CodeSubstitutions(ledger_account_code="L3"),
        )
        assert new_entries(db, start)[:2] == [
            ("release", Decimal("-60.0000"), "D", "L2"),
            ("reservation", Decimal("60.0000"), "D", "L3"),
        ]
    after = state(db, row.id)
    assert after.status == "sourcing_in_progress"
    assert held_project(db, row.id)[3] == after.ledger_account_code
    assert drift(db) == []


def test_substitution_after_approval_keeps_every_balance(lifecycle_db):
    db, _ = lifecycle_db
    _, row = approved_expired(db)
    before, start = balances(db), max_entry(db)
    substitute(db, row.id, department_code="D2")
    assert new_entries(db, start) == [
        ("release", Decimal("-60.0000"), "D", "L"),
        ("reservation", Decimal("60.0000"), "D2", "L"),
    ]
    assert balances(db) == before and drift(db) == []
    assert sub_codes(db, row.id) == ("D2", "L")


def test_only_the_remainder_moves_and_the_commitment_keeps_its_codes(lifecycle_db):
    db, _ = lifecycle_db
    _, row = approved_expired(db)
    project_id, entry, _, _ = held_project(db, row.id)
    committed = commit(
        db[0],
        Scope(db[1]),
        project_id=project_id,
        amount=Decimal("25"),
        currency="USD",
        source_type="purchase_order",
        source_id=uuid4(),
        effective_date=today(),
        actor_id=db[3],
        department_code="D",
        ledger_account_code="L",
        idempotency_key="po-commit",
        from_reservation_entry_id=entry,
    )
    before, start = balances(db), max_entry(db)
    substitute(db, row.id, department_code="D2")
    assert new_entries(db, start) == [
        ("release", Decimal("-35.0000"), "D", "L"),
        ("reservation", Decimal("35.0000"), "D2", "L"),
    ]
    assert balances(db) == before
    assert sql(db, "SELECT department_code FROM ledger_entry WHERE id=%s", (committed.id,)) == [
        ("D",)
    ]


def test_nothing_remaining_writes_nothing(lifecycle_db):
    db, _ = lifecycle_db
    _, row = approved_expired(db)
    reduce_to(db[0], Scope(db[1]), row.id, new_amount=Decimal(0), version=1, actor_id=db[3])
    start = max_entry(db)
    substitute(db, row.id, department_code="D2")
    assert new_entries(db, start) == []
    assert state(db, row.id).department_code == "D2"


def test_a_standalone_request_without_a_reservation_posts_nothing(lifecycle_db):
    db, _ = lifecycle_db
    row = standalone(db)
    expire(db, "department", "D")
    add_code(db, "department", "D2")
    start = max_entry(db)
    with tenant_transaction(db[0], Scope(db[1])):
        codes.prepare_approval(db[0], Scope(db[1]), row.id, reviewer(db), {"department_code": "D2"})
    assert new_entries(db, start) == []
    assert state(db, row.id).department_code == "D2"


def proposal(db, row, price="60", quantity="1", **header):
    revision = opened(db, row)
    line = service(db).list_lines(row.id).rows[0]
    return amendments.put(
        db[0],
        Scope(db[1]),
        row.id,
        revision.revision_no,
        AmendmentPut(
            header=AmendmentHeaderPut(**header),
            lines=[
                ReplacementLine(
                    line_id=line.id, **(BODY | {"quantity": quantity, "unit_price": price})
                )
            ],
        ),
        str(revision.version),
        db[3],
    )


def propose_and_submit(db, row, price="60", **header):
    revision = proposal(db, row, price, **header)
    submit(db, row, revision.revision_no, revision.version)
    return revision.revision_no


@pytest.mark.parametrize(
    ("price", "header", "total"),
    [
        ("60", {"department_code": "D2"}, "60.0000"),
        ("80", {}, "80.0000"),
        ("80", {"ledger_account_code": "L2"}, "80.0000"),
        ("40", {"department_code": "D2", "ledger_account_code": "L2"}, "40.0000"),
    ],
)
def test_an_approved_amendment_makes_exactly_one_new_round(lifecycle_db, price, header, total):
    db, _ = lifecycle_db
    _, row = approved(db)
    add_code(db, "department", "D2")
    add_code(db, "ledger_account", "L2")
    project_id = held_project(db, row.id)[0]
    rounds = sql(db, "SELECT funding_round FROM requisition WHERE id=%s", (row.id,))[0][0]
    start = max_entry(db)
    revision = proposal(db, row, price, **header)
    # A department is not in the material digest, yet changing it still needs approval, and the
    # comparison says so before the requester submits.
    shown = change_set(db[0], Scope(db[1]), row.id, None, lambda project_id: True)
    assert (shown.material, shown.routing) == (True, "restarts")
    submit(db, row, revision.revision_no, revision.version)
    assert state(db, row.id).amendment.status == "pending"
    assert new_entries(db, start) == []
    approve(db, row)
    want = (header.get("department_code", "D"), header.get("ledger_account_code", "L"))
    posted = [e for e in new_entries(db, start) if e[0] != "transfer"]
    assert posted == [
        ("release", Decimal("-60.0000"), "D", "L"),
        ("reservation", Decimal(total), *want),
    ]
    assert held_project(db, row.id)[0] == project_id
    assert sql(db, "SELECT funding_round FROM requisition WHERE id=%s", (row.id,)) == [
        (rounds + 1,)
    ]
    assert sub_codes(db, row.id) == want
    audit = sql(db, "SELECT before,after FROM audit_log WHERE action='project.code_change'")
    if header:
        assert len(audit) == 1
        assert (audit[0][0]["department_code"], audit[0][0]["ledger_account_code"]) == ("D", "L")
        assert (audit[0][1]["department_code"], audit[0][1]["ledger_account_code"]) == want
    else:
        assert audit == []
    assert drift(db) == []


@pytest.mark.parametrize("decision", ["reject", "return", "withdraw"])
def test_an_amendment_that_is_not_approved_moves_nothing(lifecycle_db, decision):
    db, _ = lifecycle_db
    _, row = approved(db)
    add_code(db, "department", "D2")
    start = max_entry(db)
    number = propose_and_submit(db, row, "80", department_code="D2")
    if decision == "withdraw":
        amendments.withdraw_amendment(
            db[0], Scope(db[1]), row.id, number, db[3], lambda permission: True
        )
    else:
        kwargs = {"reject_mode": "permanent"} if decision == "reject" else {}
        decide_step(db, row, reviewer(db), outcome=decision, comment="No", **kwargs)
    assert new_entries(db, start) == []
    assert state(db, row.id).department_code == "D"
    assert sub_codes(db, row.id) == ("D", "L")


@pytest.mark.parametrize("changed_by_amendment", [True, False])
def test_an_amendment_with_an_expired_code_is_returned_not_substituted(
    lifecycle_db, changed_by_amendment
):
    """The pending revision is immutable: approving is refused, nothing moves, return works."""
    db, _ = lifecycle_db
    _, row = approved(db)
    add_code(db, "department", "D2")
    add_code(db, "department", "D3")
    header = {"department_code": "D2"} if changed_by_amendment else {}
    propose_and_submit(db, row, "60" if changed_by_amendment else "80", **header)
    expired = "D2" if changed_by_amendment else "D"
    expire(db, "department", expired)

    page = inbox(
        db[0],
        Scope(db[1]),
        user_id=reviewer(db),
        view="pending",
        resolver=AuthorizationResolver(db[0], Scope(db[1])),
    )
    assert [
        (r.codes_expired, r.can_substitute_codes) for r in page.rows if r.document_id == row.id
    ] == [(True, False)]
    start = max_entry(db)
    for kwargs in ({}, {"substitutions": CodeSubstitutions(department_code="D3")}):
        with pytest.raises(ProblemError) as error:
            decide_step(db, row, reviewer(db), outcome="approve", **kwargs)
        assert error.value.checks["problem"] == "code_expired"
    assert new_entries(db, start) == []
    assert state(db, row.id).department_code == "D"
    decide_step(db, row, reviewer(db), outcome="return", comment="Choose another department")
    assert state(db, row.id).amendment is None


def test_an_unusable_new_code_is_refused_at_save_and_at_submit(lifecycle_db):
    db, _ = lifecycle_db
    _, row = approved(db)
    add_code(db, "department", "D2")
    expire(db, "department", "D2")
    with pytest.raises(ProblemError) as saved:
        proposal(db, row, department_code="D2")
    assert saved.value.code == ErrorCode.VALIDATION_FAILED
    add_code(db, "department", "D3")
    line = service(db).list_lines(row.id).rows[0]
    number, version = sql(
        db,
        "SELECT revision_no,version FROM requisition_revision WHERE requisition_id=%s "
        "AND status='draft'",
        (row.id,),
    )[0]
    revision = amendments.put(
        db[0],
        Scope(db[1]),
        row.id,
        number,
        AmendmentPut(
            header=AmendmentHeaderPut(department_code="D3"),
            lines=[ReplacementLine(line_id=line.id, **BODY)],
        ),
        str(version),
        db[3],
    )
    expire(db, "department", "D3")
    with pytest.raises(ProblemError) as sent:
        amendments.submit(
            db[0],
            Scope(db[1]),
            row.id,
            number,
            AmendmentSubmit(),
            str(revision.version),
            db[3],
        )
    assert "master_data/department_code" in str(sent.value.errors)


def test_cancelling_after_a_recode_releases_the_new_round_once(lifecycle_db):
    db, _ = lifecycle_db
    _, row = approved_expired(db)
    substitute(db, row.id, department_code="D2")
    start = max_entry(db)
    transition(
        db[0],
        Scope(db[1]),
        row.id,
        RequisitionTransitionCreate(to="cancelled", reason="Project was cancelled today"),
        str(state(db, row.id).version),
        db[3],
        lambda permission: True,
    )
    released = [e for e in new_entries(db, start) if e[0] == "release"]
    assert released == [("release", Decimal("-60.0000"), "D2", "L")]
    assert state(db, row.id).reservation.remaining == "0.0000"
    assert drift(db) == []


def on_connection(db, work, barrier=None):
    with (
        psycopg.connect(connection_url(db[0]), autocommit=True) as conn,
        correlation_context("recode-race"),
    ):
        if barrier:
            barrier.wait(timeout=10)
        return work(conn)


def test_two_concurrent_substitutions_post_one_recode(lifecycle_db):
    db, _ = lifecycle_db
    _, row = approved_expired(db)
    start = max_entry(db)
    barrier = Barrier(2)

    def run(conn):
        try:
            codes.substitute_requisition(
                conn, Scope(db[1]), db[3], row.id, {"department_code": "D2"}, "Race"
            )
            return "won"
        except ProblemError as exc:
            return exc.checks["problem"]

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(lambda _: on_connection(db, run, barrier), range(2)))
    assert sorted(results) == ["code_usable", "won"]
    assert [e[0] for e in new_entries(db, start)] == ["release", "reservation"]


def test_substitution_racing_an_award_reduction_loses_no_amount(lifecycle_db):
    db, _ = lifecycle_db
    rows = [approved(db)[1] for _ in range(5)]
    expire(db, "department", "D")
    add_code(db, "department", "D2")
    for row in rows:
        barrier = Barrier(2)
        jobs = [
            lambda conn, id=row.id: codes.substitute_requisition(
                conn, Scope(db[1]), db[3], id, {"department_code": "D2"}, "Race"
            ),
            lambda conn, id=row.id: reduce_to(
                conn, Scope(db[1]), id, new_amount=Decimal(40), version=1, actor_id=db[3]
            ),
        ]
        with ThreadPoolExecutor(2) as pool:
            for future in [pool.submit(on_connection, db, job, barrier) for job in jobs]:
                future.result(timeout=60)
        assert state(db, row.id).reservation.remaining == "40.0000"
        assert held_project(db, row.id)[2] == "D2"
    assert drift(db) == []


def test_substitution_takes_the_balance_lock_before_the_requisition(lifecycle_db):
    """P7: while a peer holds the balance, a substitution must not be holding the requisition."""
    db, _ = lifecycle_db
    _, row = approved_expired(db)
    project_id = held_project(db, row.id)[0]
    with (
        psycopg.connect(connection_url(db[0]), autocommit=True) as peer,
        ThreadPoolExecutor(1) as pool,
    ):
        with tenant_transaction(peer, Scope(db[1])):
            lock_balance(peer, Scope(db[1]), project_id)
            running = pool.submit(
                on_connection,
                db,
                lambda conn: codes.substitute_requisition(
                    conn, Scope(db[1]), db[3], row.id, {"department_code": "D2"}, "Race"
                ),
            )
            deadline = monotonic() + 20
            while not peer.execute("SELECT 1 FROM pg_locks WHERE NOT granted LIMIT 1").fetchone():
                assert monotonic() < deadline and not running.done()
                sleep(0.05)
            peer.execute("SELECT 1 FROM requisition WHERE id=%s FOR UPDATE NOWAIT", (row.id,))
        running.result(timeout=30)
    assert state(db, row.id).department_code == "D2"


def test_substitution_refuses_when_the_reservation_changed_while_it_waited(lifecycle_db):
    """P7: the reservation read before the balance lock must be the one still held after it."""
    db, _ = lifecycle_db
    _, row = approved_expired(db)
    project_id = held_project(db, row.id)[0]
    with (
        psycopg.connect(connection_url(db[0]), autocommit=True) as peer,
        ThreadPoolExecutor(1) as pool,
        correlation_context("recode-stale"),
    ):
        with tenant_transaction(peer, Scope(db[1])):
            lock_balance(peer, Scope(db[1]), project_id)
            running = pool.submit(
                on_connection,
                db,
                lambda conn: codes.substitute_requisition(
                    conn, Scope(db[1]), db[3], row.id, {"department_code": "D2"}, "Race"
                ),
            )
            deadline = monotonic() + 20
            while not peer.execute("SELECT 1 FROM pg_locks WHERE NOT granted LIMIT 1").fetchone():
                assert monotonic() < deadline and not running.done()
                sleep(0.05)
            rereserve(peer, Scope(db[1]), row.id, amount=Decimal(0), key="race", actor_id=db[3])
        with pytest.raises(ProblemError) as error:
            running.result(timeout=30)
    assert error.value.checks["problem"] == "stale_version"
    assert state(db, row.id).department_code == "D"
    assert held_project(db, row.id)[2] == "D"
