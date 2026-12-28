"""Safe notification content: closed links and context, fixed subjects, preheaders (XFN-007)."""

import re
from pathlib import Path
from uuid import uuid4

import pytest

from flo.modules.notifications import service
from flo.modules.notifications.catalogue import BY_NAME, CATALOGUE, LINK_TARGETS
from tests.notifications.conftest import member, rows, tx

ORIGIN = "https://xlr8flo.summello.com"
ROOT = Path(__file__).resolve().parents[4]
FIXTURES = ROOT / "apps/api/templates/email"
ID = "0000000a-000b-000c-000d-00000000000e"
SAMPLES = [
    f"/requisitions/{ID}",
    f"/projects/{ID}",
    f"/purchase-orders/{ID}",
    f"/sourcing/rfqs/{ID}",
    f"/vendors/{ID}",
    "/projects",
    "/approvals",
    "/reporting/exports",
    "/settings/data-export",
    "/",
]
BAD = [
    "/admin/users",
    f"/projects/{ID}/../admin",
    f"/projects/{ID}?x=1",
    f"/projects/{ID.upper()}",
    f"/purchase-orders/{ID}/",
    f"/projects/{ID}\n",
    "//evil.example",
    "https://evil.example/x",
    f"/imports/{ID}",
    "/notifications",
    "/projects/",
    "/approvals/availability",
]


def send(db, user, *, event="approval.outcome", link="/", context=None, key="k"):
    with tx(db) as scope:
        return service.notify(
            db[0],
            scope,
            event=event,
            recipients=[user],
            link=link,
            reference=None,
            context=context or {},
            idempotency_key=key,
        )


@pytest.mark.parametrize("link", BAD)
def test_a_link_outside_the_targets_is_refused_before_any_insert(header_db, link):
    user = member(header_db, "a@example.test")
    with pytest.raises(ValueError):
        send(header_db, user, link=link)
    assert rows(header_db, "SELECT count(*) FROM notification") == [(0,)]


def test_every_target_is_accepted(header_db):
    user = member(header_db, "a@example.test")
    assert len(SAMPLES) == len(LINK_TARGETS)
    for (pattern, _), link in zip(LINK_TARGETS, SAMPLES, strict=True):
        assert pattern.fullmatch(link)
        assert send(header_db, user, link=link, key=link) == 1


def test_every_target_is_a_page_the_spa_has() -> None:
    # Named exception: the password-reset mail links `/reset?token=`, a screen outside the
    # app shell (E30-S16). It is `reset_url`, built by the kernel, and never a LINK_TARGETS entry.
    routes = (ROOT / "apps/web/src/routes/route-paths.ts").read_text()
    pages = set(re.findall(r'"([^"]+)"', routes.split("ROUTE_PATHS = [")[1].split("]")[0]))
    dynamic = routes.split("DYNAMIC_PATTERNS = {")[1].split("}")[0]
    regexes = [
        re.compile(f"^{path.replace(':id', '[0-9a-f-]{36}')}$")
        for path in re.findall(r'"([^"]+)"', dynamic)
    ]
    assert pages and regexes
    for pattern, _ in LINK_TARGETS:
        # a target with no sample above is checked as its own literal path
        literal = pattern.pattern.strip("^$")
        sample = next((s for s in SAMPLES if pattern.fullmatch(s)), literal)
        assert sample in pages or any(r.search(sample) for r in regexes), sample


@pytest.mark.parametrize(
    "event,context",
    [
        ("approval.outcome", {"amount": "1.00"}),
        ("purchase_order.issued", {"number": "PO-1"}),
        *[(e.name, {"link": "/x"}) for e in CATALOGUE],
    ],
)
def test_context_outside_the_events_keys_is_refused(header_db, event, context):
    user = member(header_db, "a@example.test")
    with pytest.raises(ValueError):
        send(header_db, user, event=event, context=context)
    assert rows(header_db, "SELECT count(*) FROM notification") == [(0,)]


def test_no_event_lets_a_caller_set_the_link() -> None:
    assert all("link" not in e.context_keys for e in CATALOGUE)


def test_a_refused_recipient_is_linked_home(header_db):
    allowed, refused = member(header_db, "a@example.test"), member(header_db, "b@example.test")
    link = f"/projects/{ID}"
    with tx(header_db) as scope:
        service.notify(
            header_db[0],
            scope,
            event="project.risk_high",
            recipients=[allowed, refused],
            link=link,
            reference="PRJ-1",
            context={},
            idempotency_key="k",
            link_allowed=lambda user: user == allowed,
        )
    assert dict(rows(header_db, "SELECT recipient_id,link FROM notification")) == {
        allowed: link,
        refused: "/",
    }


def test_an_immediate_email_carries_the_code_subject_and_absolute_link(header_db):
    user = member(header_db, "a@example.test")
    send(header_db, user, event="security.password_reset", link="/approvals")
    [(payload,)] = rows(header_db, "SELECT payload FROM outbox")
    assert payload["subject"] == "XLR8 FLO: Password Reset"
    assert payload["context"] == {"link": ORIGIN + "/approvals"}


def test_email_link_is_absolute_and_closed() -> None:
    assert service.email_link(f"/vendors/{ID}") == f"{ORIGIN}/vendors/{ID}"
    assert service.email_link("/approvals") == ORIGIN + "/approvals"
    for path in ("/notifications", "/admin", f"/vendors/{uuid4()}/edit"):
        with pytest.raises(ValueError):
            service.email_link(path)


@pytest.mark.parametrize("event", [e.name for e in CATALOGUE])
def test_subject_is_the_fixed_label_and_nothing_else(event) -> None:
    subject = service.subject_for(event)
    assert subject == f"XLR8 FLO: {BY_NAME[event].label}"
    assert "{" not in subject
    # the brand prefix aside ("XLR8"), no digit run and no currency amount
    assert not re.search(r"\d{3}|\b[A-Z]{3}\s?\d", subject.removeprefix("XLR8 FLO: "))


def test_the_kernel_reset_subject_equals_the_catalogue_one() -> None:
    source = (ROOT / "apps/api/src/flo/kernel/identity/reset.py").read_text()
    assert f'subject="{service.subject_for("security.password_reset")}"' in source
    with pytest.raises(ValueError):
        service.subject_for("nope")


PREHEADER = (
    '<div style="display:none;max-height:0;overflow:hidden">You have an update in XLR8 FLO. '
    "Open the app to see it." + "&#8204;&nbsp;" * 200 + "</div>"
)
# fixture -> the top-level variables its emitter may send (the digest is not a catalogue event)
VARIABLES = {
    "approval_outcome": BY_NAME["approval.outcome"].context_keys | {"link"},
    "approval_digest": BY_NAME["approval.reminder"].context_keys | {"link"},
    "import_finished": BY_NAME["import.finished"].context_keys | {"link"},
    "import_failed": BY_NAME["import.failed"].context_keys | {"link"},
    "password_reset": BY_NAME["security.password_reset"].context_keys | {"link"},
    "vendor_document_expiry": BY_NAME["vendor_document.expiry"].context_keys | {"link"},
    "trial_ending": BY_NAME["account.trial_ending"].context_keys | {"link"},
    "trial_ended": BY_NAME["account.trial_ended"].context_keys | {"link"},
    "trial_deletion": BY_NAME["account.trial_deletion"].context_keys | {"link"},
    "notification_digest": frozenset({"items", "more", "home_link"}),
}


@pytest.mark.parametrize("name", VARIABLES)
def test_fixture_opens_with_the_preheader_and_uses_only_allowed_variables(name) -> None:
    html = (FIXTURES / f"{name}.html").read_text()
    head, body = html.split("<body>")
    assert body.lstrip().startswith(PREHEADER)
    assert "{{" not in head and "{%" not in head
    used = set(re.findall(r"\{\{\s*(\w+)", html)) | set(
        re.findall(r"\{%\s*(?:for \w+ in|if)\s+(\w+)", html)
    )
    loop = set(re.findall(r"\{%\s*for (\w+) in", html))
    assert used - loop <= VARIABLES[name], used
    if name == "password_reset":
        assert '<a href="{{ reset_url }}">' in html
    else:
        assert re.search(r'href="\{\{ (link|item\.link) \}\}"', html)


def test_an_expiry_item_without_a_link_has_no_anchor() -> None:
    html = (FIXTURES / "vendor_document_expiry.html").read_text()
    linked, plain = re.search(
        r"\{% if item\.link %\}(.*?)\{% else %\}(.*?)\{% endif %\}", html
    ).groups()
    assert '<a href="{{ item.link }}">' in linked
    assert "<a" not in plain and "item.link" not in plain
    assert html.count("<a") == 1
    for field in ("vendor_number", "vendor_name", "type_code", "threshold", "expiry_date"):
        assert f"item.{field}" in html
