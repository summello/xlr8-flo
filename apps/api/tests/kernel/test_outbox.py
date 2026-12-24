from __future__ import annotations

import importlib.util
import json
import os
import smtplib
from collections.abc import Iterator, Mapping
from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from pathlib import Path
from types import ModuleType
from typing import cast
from uuid import UUID, uuid4

import psycopg
import pytest
from psycopg import sql

from flo.kernel.adapters.resend import ResendEmailSender, create_resend_sender
from flo.kernel.adapters.smtp import SmtpEmailSender
from flo.kernel.config import Settings
from flo.kernel.email import create_email_sender
from flo.kernel.logging import correlation_context
from flo.kernel.outbox import OutboxDispatcher, OutboxStore, email_handler
from flo.kernel.outbox.dispatcher import DispatcherConnection, PermanentOutboxError
from flo.kernel.outbox.store import (
    OutboxConnection,
    OutboxRecord,
    OutboxState,
    WorkerOutboxStore,
)
from flo.kernel.ports.email import (
    EmailAttachment,
    PermanentEmailError,
    TransientEmailError,
)
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction

ROOT = Path(__file__).resolve().parents[4]
IDENTITY_MIGRATION = ROOT / "migrations" / "20260824_0002_identity.py"
SESSION_MIGRATION = ROOT / "migrations" / "20260825_0004_session.py"
AUDIT_MIGRATION = ROOT / "migrations" / "20260825_0005_audit_log.py"
JOBS_MIGRATION = ROOT / "migrations" / "20260825_0007_jobs_outbox.py"
RESET_MIGRATION = ROOT / "migrations" / "20260825_0010_password_reset.py"
DIGEST_MIGRATION = ROOT / "migrations" / "20261203_0100_email_digest.py"
SIGNUP_MIGRATION = ROOT / "migrations" / "20261212_0140_self_serve_signup.py"
PLAN_MIGRATION = ROOT / "migrations" / "20261212_0142_plan_limits.py"


def _load_migration(path: Path, name: str) -> ModuleType:
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec is not None and spec.loader is not None
    migration = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(migration)
    return migration


def _drop_objects(connection: psycopg.Connection[tuple[object, ...]]) -> None:
    connection.execute("DROP TABLE IF EXISTS email_message_route")
    connection.execute("DROP TABLE IF EXISTS organization_code")
    connection.execute("DROP TABLE IF EXISTS plan")
    connection.execute("DROP TABLE IF EXISTS outbox")
    connection.execute("DROP TABLE IF EXISTS job")
    connection.execute("DROP TABLE IF EXISTS signup_rate_limit")
    connection.execute("DROP TABLE IF EXISTS signup_token")
    connection.execute("DROP TABLE IF EXISTS signup_request")
    connection.execute("DROP TABLE IF EXISTS password_reset_rate_limit")
    connection.execute("DROP TABLE IF EXISTS password_reset")
    connection.execute("DROP TABLE IF EXISTS session_security_event")
    connection.execute("DROP TABLE IF EXISTS auth_session")
    rows = connection.execute(
        "SELECT tablename FROM pg_catalog.pg_tables "
        "WHERE schemaname = 'public' AND tablename LIKE 'audit_log_%'"
    ).fetchall()
    for row in rows:
        connection.execute(
            sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(cast(str, row[0])))
        )
    connection.execute("DROP TABLE IF EXISTS audit_log")
    connection.execute("DROP FUNCTION IF EXISTS raise_append_only()")
    connection.execute("DROP FUNCTION IF EXISTS reject_session_security_event_mutation()")
    connection.execute("DROP TABLE IF EXISTS identity")


@pytest.fixture
def outbox_database() -> Iterator[psycopg.Connection[tuple[object, ...]]]:
    configured = os.environ.get("TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    database_url = configured or "postgresql://flo:flo-local@127.0.0.1:5432/flo_test"
    database_url = database_url.replace("postgresql+psycopg://", "postgresql://", 1)
    try:
        connection = psycopg.connect(database_url, autocommit=True)
    except psycopg.Error as error:
        if configured:
            pytest.fail(f"configured Postgres is unavailable: {type(error).__name__}")
        pytest.skip("local Postgres is unavailable; run the repository stack")
        raise
    _drop_objects(connection)
    _load_migration(IDENTITY_MIGRATION, "outbox_identity_migration").upgrade(connection)
    _load_migration(SESSION_MIGRATION, "outbox_session_migration").upgrade(connection)
    _load_migration(AUDIT_MIGRATION, "outbox_audit_migration").upgrade(connection)
    _load_migration(JOBS_MIGRATION, "outbox_migration").upgrade(connection)
    _load_migration(RESET_MIGRATION, "outbox_reset_migration").upgrade(connection)
    _load_migration(SIGNUP_MIGRATION, "outbox_signup_migration").upgrade(connection)
    # the outbox half only: this database has no notification table
    connection.execute(
        _load_migration(DIGEST_MIGRATION, "outbox_digest_migration").OUTBOX_UPGRADE_SQL
    )
    # the claim reads the demo marker of an org-scoped row; this database has no registry
    connection.execute("CREATE TABLE organization_code (org_id uuid, is_demo boolean)")
    _load_migration(PLAN_MIGRATION, "outbox_plan_migration").upgrade(connection)
    try:
        yield connection
    finally:
        _drop_objects(connection)
        connection.close()


def _register(connection, org_id) -> None:
    """The kernel writes work only for a tenant that still has its code row (E18-S08 P9, P17)."""
    connection.execute(
        "INSERT INTO organization_code (org_id) SELECT %s "
        "WHERE NOT EXISTS (SELECT 1 FROM organization_code WHERE org_id = %s)",
        (org_id, org_id),
    )


def _add_email(
    connection: psycopg.Connection[tuple[object, ...]],
    org_id: UUID,
    *,
    key: str = "send-purchase-order-42",
) -> UUID:
    _register(connection, org_id)
    with (
        correlation_context("po-issue-request"),
        tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)),
    ):
        return (
            OutboxStore(cast(OutboxConnection, connection), Scope(org_id))
            .add_email(
                to="buyer@example.invalid",
                template="purchase-order-issued-v1",
                context={"purchase_order": "PO-00042"},
                idempotency_key=key,
            )
            .id
        )


def test_business_change_and_outbox_row_commit_or_roll_back_together(
    outbox_database: psycopg.Connection[tuple[object, ...]],
) -> None:
    connection = outbox_database
    org_id = uuid4()
    business_table = f"outbox_business_{uuid4().hex[:12]}"
    committed, rolled_back = uuid4(), uuid4()
    _register(connection, org_id)
    connection.execute(
        sql.SQL("CREATE TABLE {} (id uuid PRIMARY KEY)").format(sql.Identifier(business_table))
    )
    try:
        with (
            correlation_context("commit-request"),
            tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)),
        ):
            connection.execute(
                sql.SQL("INSERT INTO {} VALUES (%s)").format(sql.Identifier(business_table)),
                (committed,),
            )
            OutboxStore(cast(OutboxConnection, connection), Scope(org_id)).add_email(
                to="vendor@example.invalid",
                template="po-v1",
                context={"id": str(committed)},
                idempotency_key="committed-effect",
            )

        with (
            pytest.raises(RuntimeError, match="forced rollback"),
            correlation_context("rollback-request"),
            tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)),
        ):
            connection.execute(
                sql.SQL("INSERT INTO {} VALUES (%s)").format(sql.Identifier(business_table)),
                (rolled_back,),
            )
            OutboxStore(cast(OutboxConnection, connection), Scope(org_id)).add_email(
                to="vendor@example.invalid",
                template="po-v1",
                context={"id": str(rolled_back)},
                idempotency_key="rolled-back-effect",
            )
            raise RuntimeError("forced rollback")

        assert connection.execute(
            sql.SQL("SELECT id FROM {}").format(sql.Identifier(business_table))
        ).fetchall() == [(committed,)]
        assert connection.execute(
            "SELECT idempotency_key, correlation_id FROM outbox"
        ).fetchall() == [("committed-effect", "commit-request")]
    finally:
        connection.execute(
            sql.SQL("DROP TABLE IF EXISTS {}").format(sql.Identifier(business_table))
        )


class AmbiguousEmailSender:
    def __init__(self) -> None:
        self.delivered: dict[str, str] = {}
        self.calls: list[str] = []

    def send(
        self,
        to: str,
        template: str,
        context: Mapping[str, object],
        idempotency_key: str,
    ) -> str:
        assert to == "buyer@example.invalid"
        assert template == "purchase-order-issued-v1"
        assert context == {"purchase_order": "PO-00042"}
        self.calls.append(idempotency_key)
        existing = self.delivered.get(idempotency_key)
        if existing is not None:
            return existing
        message_id = "provider-message-42"
        self.delivered[idempotency_key] = message_id
        raise TransientEmailError("ambiguous provider timeout")


def test_ambiguous_timeout_retry_delivers_once_and_records_provider_id(
    outbox_database: psycopg.Connection[tuple[object, ...]],
) -> None:
    connection = outbox_database
    org_id = uuid4()
    outbox_id = _add_email(connection, org_id)
    sender = AmbiguousEmailSender()
    dispatcher = OutboxDispatcher(
        cast(DispatcherConnection, connection),
        {"email": email_handler(sender)},
        random_fraction=lambda: 0.0,
    )

    first = dispatcher.run()
    assert first.retried == 1
    connection.execute(
        "UPDATE outbox SET run_after = CURRENT_TIMESTAMP WHERE id = %s", (outbox_id,)
    )
    second = dispatcher.run()

    assert second.sent == 1
    assert sender.calls == ["send-purchase-order-42", "send-purchase-order-42"]
    assert sender.delivered == {"send-purchase-order-42": "provider-message-42"}
    assert connection.execute(
        "SELECT state, attempts, provider_message_id, sent_at IS NOT NULL, payload "
        "FROM outbox WHERE id = %s",
        (outbox_id,),
    ).fetchone() == (
        "sent",
        2,
        "provider-message-42",
        True,
        {"template": "purchase-order-issued-v1"},
    )
    assert connection.execute(
        "SELECT action, correlation_id FROM audit_log "
        "WHERE org_id = %s AND target_id = %s ORDER BY occurred_at",
        (org_id, outbox_id),
    ).fetchall() == [
        ("outbox.retry", "po-issue-request"),
        ("outbox.sent", "po-issue-request"),
    ]


def test_permanent_provider_rejection_goes_dead_without_retry(
    outbox_database: psycopg.Connection[tuple[object, ...]],
) -> None:
    connection = outbox_database
    org_id = uuid4()
    outbox_id = _add_email(connection, org_id, key="permanent-rejection")
    connection.execute(  # held back by a cap for ten days before this attempt
        "UPDATE outbox SET created_at = now() - interval '10 days', "
        "run_after = now() - interval '10 days'"
    )

    class RejectingSender:
        def send(self, *_: object) -> str:
            raise PermanentEmailError("recipient is invalid")

    summary = OutboxDispatcher(
        cast(DispatcherConnection, connection),
        {"email": email_handler(RejectingSender())},
        random_fraction=lambda: 0.0,
    ).run()

    assert summary.dead == 1
    assert summary.retried == 0
    assert connection.execute(
        "SELECT state, attempts, last_error FROM outbox WHERE id = %s", (outbox_id,)
    ).fetchone() == ("dead", 1, "recipient is invalid")
    with tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)):
        store = OutboxStore(cast(OutboxConnection, connection), Scope(org_id))
        dead = store.list_dead()
        # the monitor's window starts when it gave up, not when it was written (E18-S13 P13)
        assert store.count_dead(datetime.now(UTC) - timedelta(days=7)) == 1
    assert [row.id for row in dead] == [outbox_id]


def _outbox_record(payload: dict[str, object]) -> OutboxRecord:
    now = datetime.now(UTC)
    return OutboxRecord(
        id=uuid4(),
        org_id=uuid4(),
        identity_id=None,
        topic="email",
        payload=payload,
        state=OutboxState.PENDING,
        attempts=1,
        max_attempts=5,
        run_after=now,
        locked_at=now,
        last_error=None,
        provider_message_id=None,
        idempotency_key="email-key",
        correlation_id="request-correlation",
        expires_at=None,
    )


def test_deleted_email_payload_field_fails_as_missing_not_by_absence() -> None:
    class UnusedSender:
        def send(self, *_: object) -> str:
            raise AssertionError("provider must not run for an invalid payload")

    deliver = email_handler(UnusedSender())
    with pytest.raises(PermanentOutboxError, match="MISSING.*context"):
        deliver(_outbox_record({"to": "a@example.invalid", "template": "v1"}))


def test_deleted_required_topic_mapping_fails_as_missing() -> None:
    with pytest.raises(RuntimeError, match="MISSING outbox handlers: email"):
        OutboxDispatcher(
            cast(DispatcherConnection, object()),
            {},
            random_fraction=lambda: 0.0,
        )


def test_outbox_write_guards_fail_closed_before_database_access(
    outbox_database: psycopg.Connection[tuple[object, ...]],
) -> None:
    store = OutboxStore(cast(OutboxConnection, outbox_database), Scope(uuid4()))
    with pytest.raises(RuntimeError, match="correlation"):
        store.add("email", {}, idempotency_key="key")
    with correlation_context("guard-request"):
        with pytest.raises(ValueError, match="topic"):
            store.add("", {}, idempotency_key="key")
        with pytest.raises(ValueError, match="idempotency"):
            store.add("email", {}, idempotency_key="")
        with pytest.raises(ValueError, match="between 1 and 5"):
            store.add("email", {}, idempotency_key="key", max_attempts=0)


def test_resend_adapter_passes_idempotency_and_returns_message_id() -> None:
    captured: dict[str, object] = {}

    def request(
        url: str, headers: Mapping[str, str], body: bytes, timeout: float
    ) -> tuple[int, bytes]:
        captured.update(url=url, headers=headers, body=json.loads(body), timeout=timeout)
        return 200, b'{"id":"resend-message-7"}'

    sender = ResendEmailSender(
        "provider-secret",
        "noreply@example.invalid",
        timeout_seconds=3.0,
        requester=request,
    )

    assert (
        sender.send("buyer@example.invalid", "template-v2", {"name": "Buyer"}, "effect-key-7")
        == "resend-message-7"
    )
    headers = cast(Mapping[str, str], captured["headers"])
    assert headers["Idempotency-Key"] == "effect-key-7"
    assert headers["Authorization"] == "Bearer provider-secret"
    assert captured["body"] == {
        "from": "noreply@example.invalid",
        "to": ["buyer@example.invalid"],
        "template": {"id": "template-v2", "variables": {"name": "Buyer"}},
    }


@pytest.mark.parametrize(
    ("status", "body", "error"),
    (
        (429, b"{}", TransientEmailError),
        (503, b"{}", TransientEmailError),
        (
            409,
            b'{"name":"concurrent_idempotent_requests"}',
            TransientEmailError,
        ),
        (409, b'{"name":"invalid_idempotent_request"}', PermanentEmailError),
        (422, b"{}", PermanentEmailError),
    ),
)
def test_resend_classifies_http_failures(
    status: int, body: bytes, error: type[RuntimeError]
) -> None:
    sender = ResendEmailSender(
        "provider-secret",
        "noreply@example.invalid",
        requester=lambda *_: (status, body),
    )
    with pytest.raises(error):
        sender.send("buyer@example.invalid", "template", {}, "key")


def test_resend_invalid_success_document_is_transient_and_secret_safe() -> None:
    secret = "provider-secret-not-for-errors"
    sender = ResendEmailSender(
        secret,
        "noreply@example.invalid",
        requester=lambda *_: (200, b"{}"),
    )
    with pytest.raises(TransientEmailError) as failure:
        sender.send("buyer@example.invalid", "template", {}, "key")
    assert secret not in str(failure.value)


class FakeSmtp:
    def __init__(self, refused: Mapping[str, object] | None = None) -> None:
        self.refused = refused or {}
        self.message: EmailMessage | None = None

    def __enter__(self) -> FakeSmtp:
        return self

    def __exit__(self, *_: object) -> None:
        return None

    def send_message(self, message: EmailMessage) -> Mapping[str, object]:
        self.message = message
        return self.refused


def test_smtp_adapter_passes_a_deterministic_provider_key_header() -> None:
    smtp = FakeSmtp()
    sender = SmtpEmailSender(
        "localhost",
        1025,
        "noreply@xlr8flo.local",
        smtp_factory=lambda *_: cast(smtplib.SMTP, smtp),
    )
    first = sender.send("buyer@example.invalid", "template-v1", {"id": 42}, "same-key")
    second = sender.send("buyer@example.invalid", "template-v1", {"id": 42}, "same-key")

    assert first == second
    assert smtp.message is not None
    assert smtp.message["Resend-Idempotency-Key"] == "same-key"
    assert smtp.message["Message-ID"] == f"<{first}@xlr8flo.local>"


def test_email_provider_is_selected_only_by_configuration() -> None:
    smtp = create_email_sender(Settings(email_provider="smtp"))
    resend = create_email_sender(
        Settings(email_provider="resend", resend_api_key="configured-provider-secret")
    )
    assert isinstance(smtp, SmtpEmailSender)
    assert isinstance(resend, ResendEmailSender)
    assert isinstance(
        create_resend_sender(Settings(resend_api_key="configured-provider-secret")),
        ResendEmailSender,
    )
    with pytest.raises(RuntimeError, match="RESEND_API_KEY"):
        create_resend_sender(Settings())


def test_email_without_attachments_reaches_a_sender_that_has_no_such_parameter() -> None:
    class OldSender:
        def send(self, to: str, template: str, context: object, idempotency_key: str) -> str:
            return "old-1"

    deliver = email_handler(OldSender())
    payload = {"to": "a@example.invalid", "template": "v1", "context": {}}
    assert (
        deliver(_outbox_record(payload)) == "old-1"
    )  # plant: always passing attachments= -> TypeError


def test_email_attachments_are_decoded_and_malformed_ones_are_permanent() -> None:
    seen: list[object] = []

    class Sender:
        def send(self, to, template, context, idempotency_key, attachments=()):  # type: ignore[no-untyped-def]
            seen.extend(attachments)
            return "m"

    deliver = email_handler(Sender())
    base = {"to": "a@example.invalid", "template": "v1", "context": {}}
    good = [{"filename": "a.pdf", "content_type": "application/pdf", "content_b64": "AQID"}]
    deliver(_outbox_record(base | {"attachments": good}))
    assert seen == [EmailAttachment("a.pdf", "application/pdf", b"\x01\x02\x03")]
    for bad in ("x", [{"filename": "a"}], [good[0] | {"content_b64": "***"}]):
        with pytest.raises(PermanentOutboxError):
            deliver(_outbox_record(base | {"attachments": bad}))


def test_adapters_carry_the_attachment_only_when_given() -> None:
    attachment = EmailAttachment("PO-1.pdf", "application/pdf", b"%PDF")
    captured: dict[str, object] = {}

    def request(url: str, headers: Mapping[str, str], body: bytes, timeout: float):  # type: ignore[no-untyped-def]
        captured["body"] = json.loads(body)
        return 200, b'{"id":"r1"}'

    resend = ResendEmailSender("provider-secret", "noreply@example.invalid", requester=request)
    resend.send("a@example.invalid", "t", {}, "k", attachments=[attachment])
    assert captured["body"]["attachments"] == [  # type: ignore[index]
        {"filename": "PO-1.pdf", "content": "JVBERg==", "content_type": "application/pdf"}
    ]
    resend.send("a@example.invalid", "t", {}, "k")
    assert "attachments" not in captured["body"]  # type: ignore[operator]
    assert "tags" not in captured["body"]  # type: ignore[operator]
    resend.send("a@example.invalid", "po-issue-v1", {}, "k")  # E13-S32: PO mail is tagged
    assert captured["body"]["tags"] == [{"name": "kind", "value": "po"}]  # type: ignore[index]
    smtp = FakeSmtp()
    sender = SmtpEmailSender(
        "localhost", 1025, "noreply@xlr8flo.local", smtp_factory=lambda *_: cast(smtplib.SMTP, smtp)
    )
    sender.send("a@example.invalid", "t", {}, "k", attachments=[attachment])
    assert smtp.message is not None
    [part] = list(smtp.message.iter_attachments())
    assert part.get_filename() == "PO-1.pdf" and part.get_content() == b"%PDF"


def test_outbox_payload_has_an_attachments_key_only_when_given(outbox_database) -> None:
    connection = outbox_database
    org_id = uuid4()
    _register(connection, org_id)
    with (
        correlation_context("attach"),
        tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)),
    ):
        store = OutboxStore(cast(OutboxConnection, connection), Scope(org_id))
        plain = store.add_email(
            to="a@example.invalid", template="t", context={}, idempotency_key="1"
        )
        withpdf = store.add_email(
            to="a@example.invalid",
            template="t",
            context={},
            idempotency_key="2",
            attachments=[EmailAttachment("a.pdf", "application/pdf", b"\x00")],
        )
    assert "attachments" not in plain.payload
    assert withpdf.payload["attachments"] == [
        {"filename": "a.pdf", "content_type": "application/pdf", "content_b64": "AA=="}
    ]


@pytest.mark.parametrize(("count", "step"), [(80, 100), (79, 90)])
def test_email_sends_quota_counts_sent_rows_of_the_last_24_hours(
    outbox_database, count: int, step: int
) -> None:
    import asyncio

    from flo.api.internal import _email_sends_24h, collect_quota_readings
    from flo.modules.ops.quota import step_for

    connection = outbox_database
    org_id = uuid4()
    insert = (
        "INSERT INTO outbox (id, org_id, topic, payload, idempotency_key, state, "
        "provider_message_id, sent_at, correlation_id) "
        "VALUES (%s, %s, 'email', '{}', %s, 'sent', 'm', now() - %s * interval '1 hour', 'c')"
    )
    with tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)):
        for n in range(count):
            connection.execute(insert, (uuid4(), org_id, f"k{n}", 1))
        connection.execute(insert, (uuid4(), org_id, "old", 25))  # outside the window
    url = os.environ.get("TEST_DATABASE_URL") or os.environ["DATABASE_URL"]
    settings = Settings(database_url=url.replace("postgresql+psycopg://", "postgresql://", 1))
    assert asyncio.run(_email_sends_24h(settings)) == count

    from tests.test_internal import _collectors

    readings = asyncio.run(collect_quota_readings(_collectors({"email_sends": count})))
    [email] = [r for r in readings if r.metric == "email_sends"]
    assert step_for(email.current, email.trigger) == step  # against the 80/day trigger


def test_dispatcher_forwards_a_subject_only_when_the_payload_has_one() -> None:
    seen: list[object] = []

    class Sender:
        def send(self, to, template, context, idempotency_key, attachments=(), subject=None):  # type: ignore[no-untyped-def]
            seen.append(subject)
            return "m"

    class OldSender:
        def send(self, to: str, template: str, context: object, idempotency_key: str) -> str:
            return "old"

    base = {"to": "a@example.invalid", "template": "v1", "context": {}}
    email_handler(Sender())(_outbox_record(base | {"subject": "XLR8 FLO: Approval Decided"}))
    assert seen == ["XLR8 FLO: Approval Decided"]
    assert email_handler(OldSender())(_outbox_record(dict(base))) == "old"
    with pytest.raises(PermanentOutboxError, match="invalid field types"):
        email_handler(Sender())(_outbox_record(base | {"subject": 5}))


def test_adapters_set_the_subject_only_when_given_and_refuse_header_injection() -> None:
    bodies: list[dict[str, object]] = []

    def request(url: str, headers: Mapping[str, str], body: bytes, timeout: float):  # type: ignore[no-untyped-def]
        bodies.append(json.loads(body))
        return 200, b'{"id":"r1"}'

    resend = ResendEmailSender("provider-secret", "noreply@example.invalid", requester=request)
    resend.send("a@example.invalid", "t", {}, "k", subject="Hello")
    resend.send("a@example.invalid", "t", {}, "k")
    assert bodies[0]["subject"] == "Hello" and "subject" not in bodies[1]
    with pytest.raises(PermanentEmailError):
        resend.send("a@example.invalid", "t", {}, "k", subject="a\r\nBcc: x")
    assert len(bodies) == 2  # nothing sent

    smtp = FakeSmtp()
    sender = SmtpEmailSender(
        "localhost", 1025, "noreply@xlr8flo.local", smtp_factory=lambda *_: cast(smtplib.SMTP, smtp)
    )
    sender.send("a@example.invalid", "template-v1", {}, "k", subject="Hello")
    assert smtp.message is not None and smtp.message["Subject"] == "Hello"
    sender.send("a@example.invalid", "template-v1", {}, "k")
    assert smtp.message["Subject"] == "template-v1"
    for bad in ("a\rb", "a\nb"):
        with pytest.raises(PermanentEmailError, match="subject"):
            sender.send("a@example.invalid", "template-v1", {}, "k", subject=bad)


def test_outbox_payload_has_a_subject_key_only_when_given(outbox_database) -> None:
    connection = outbox_database
    org_id = uuid4()
    _register(connection, org_id)
    with (
        correlation_context("subject"),
        tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)),
    ):
        store = OutboxStore(cast(OutboxConnection, connection), Scope(org_id))
        # vendor and invitation mail pass none: their payloads are unchanged
        plain = store.add_email(
            to="a@example.invalid", template="t", context={}, idempotency_key="1"
        )
        titled = store.add_email(
            to="a@example.invalid", template="t", context={}, idempotency_key="2", subject="S"
        )
    assert set(plain.payload) == {"to", "template", "context"}
    assert titled.payload["subject"] == "S"


def _plan_tenant(connection, org_id, *, sent: int, template: str = "rfq-v1") -> None:
    _register(connection, org_id)
    with tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)):
        connection.execute(
            "INSERT INTO outbox (id, org_id, topic, payload, idempotency_key, state, "
            "provider_message_id, sent_at, correlation_id) "
            "SELECT gen_random_uuid(), %s, 'email', jsonb_build_object('template', %s::text), "
            "'sent-' || n, 'sent', 'm' || n, now(), 'c' FROM generate_series(1, %s) n",
            (org_id, template, sent),
        )


def _queue(connection, org_id, template: str) -> UUID:
    _register(connection, org_id)
    with (
        correlation_context("plan"),
        tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)),
    ):
        return (
            OutboxStore(cast(OutboxConnection, connection), Scope(org_id))
            .add_email(
                to="a@example.invalid",
                template=template,
                context={},
                idempotency_key=f"{template}-{uuid4()}",
            )
            .id
        )


def _claim_all(connection, clock=None) -> tuple[set[UUID], object]:
    store = WorkerOutboxStore(cast(OutboxConnection, connection), clock)
    claimed: set[UUID] = set()
    hold = None
    while True:
        with connection.transaction():
            row = store.claim(cap=1000, reserve=0)
        hold = store.plan_hold or hold
        if row is None:
            return claimed, hold
        claimed.add(row.id)


def test_monthly_email_limit_queues_and_never_counts_security_or_purchase_orders(
    outbox_database,
) -> None:
    connection = outbox_database
    full, other = uuid4(), uuid4()
    _plan_tenant(connection, full, sent=300)
    _plan_tenant(connection, other, sent=0)
    metered = _queue(connection, full, "invitation-v1")
    exempt = {_queue(connection, full, t) for t in ("po-issued-v1", "po-cancelled-v1")}
    exempt.add(_queue(connection, other, "invitation-v1"))
    identity = uuid4()
    connection.execute(
        "INSERT INTO identity (id, email, password_hash) "
        "VALUES (%s, 'i@example.invalid', '$argon2id$v=19$x')",
        (identity,),
    )
    signup = uuid4()
    connection.execute(
        "INSERT INTO signup_request (id, email, full_name, company, password_hash, token_hash, "
        "terms_version, accepted_at, created_at, last_sent_at, expires_at) VALUES (%s, "
        "'s@example.invalid', 'S', 'Co', '$argon2id$v=19$x', %s, '1', now(), now(), now(), "
        "now() + interval '1 hour')",
        (signup, "a" * 64),
    )
    for column, owner in (("identity_id", identity), ("signup_id", signup)):
        row_id = uuid4()
        connection.execute(
            f"INSERT INTO outbox (id, {column}, topic, payload, idempotency_key, "
            "correlation_id, expires_at) VALUES (%s, %s, 'email', '{}', %s, 'c', "
            "now() + interval '1 hour')",
            (row_id, owner, str(row_id)),
        )

    claimed, hold = _claim_all(connection)
    assert metered not in claimed
    assert exempt <= claimed
    assert len(claimed) == len(exempt) + 2  # plus the identity and signup rows
    assert (hold.orgs, hold.held) == (1, 1)
    assert connection.execute(
        "SELECT state, attempts, locked_at FROM outbox WHERE id = %s", (metered,)
    ).fetchone() == ("pending", 0, None)

    # the first of next month the count starts again
    def next_month() -> datetime:
        now = datetime.now(UTC)
        return (now.replace(day=1) + timedelta(days=32)).replace(day=1, hour=0, minute=1)

    claimed, hold = _claim_all(connection, next_month)
    assert claimed == {metered} and hold is None


def test_sent_purchase_order_rows_are_not_counted(outbox_database) -> None:
    connection = outbox_database
    org_id = uuid4()
    _plan_tenant(connection, org_id, sent=299)
    store = WorkerOutboxStore(cast(OutboxConnection, connection))
    with connection.transaction():
        connection.execute("UPDATE organization_code SET max_monthly_emails = 300")
    connection.execute(  # sent PO mail is routed for provider events (E13-S10)
        "CREATE TABLE email_message_route (provider_message_id text PRIMARY KEY, "
        "org_id uuid, outbox_id uuid)"
    )
    po = _queue(connection, org_id, "po-cancelled-v1")
    with connection.transaction():
        row = store.claim(cap=1000, reserve=0)  # the platform cap is not under test
    assert row is not None and row.id == po
    with tenant_transaction(cast(OutboxConnection, connection), Scope(org_id)):
        store.sent(row, "provider-po")
    assert connection.execute("SELECT payload FROM outbox WHERE id = %s", (po,)).fetchone() == (
        {"template": "po-cancelled-v1"},
    )
    next_mail = _queue(connection, org_id, "invitation-v1")
    assert _claim_all(connection)[0] == {next_mail}


def test_dispatcher_logs_the_plan_hold_once_per_tick(outbox_database, caplog) -> None:
    connection = outbox_database
    org_id = uuid4()
    _plan_tenant(connection, org_id, sent=300)
    _queue(connection, org_id, "invitation-v1")
    _queue(connection, org_id, "rfq-v1")
    dispatcher = OutboxDispatcher(
        connection, {"email": lambda row: "m"}, random_fraction=lambda: 0.0
    )
    with caplog.at_level("WARNING"):
        dispatcher.run()
    assert [r.message for r in caplog.records if r.message.startswith("quota.plan")] == [
        "quota.plan_email_hold orgs=1 held=2 runbook=docs/ops/plans.md"
    ]
