"""AI assistant connections: OAuth 2.1 authorization code with PKCE for one `read` scope (E30-S14).

A token is not a session (P8). Only hashes of codes and tokens are stored. Every function takes a
psycopg connection in autocommit mode and opens its own transaction.
"""

from __future__ import annotations

import base64
import hmac
import re
import secrets
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Any, cast
from urllib.parse import parse_qs, urlencode, urlsplit, urlunsplit
from uuid import UUID, uuid4

from flo.kernel.audit.writer import ActorKind, AuditActor, audit_event
from flo.kernel.email import APP_ORIGIN
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.outbox import IdentityOutboxStore
from flo.kernel.ports.client_metadata import ClientDocument, ClientMetadata, ClientMetadataError
from flo.kernel.session.store import audit_ended_connections, hash_session_token
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import set_local_org, tenant_transaction
from flo.kernel.tenancy.suspension import access_state

ISSUER = APP_ORIGIN
RESOURCE = f"{APP_ORIGIN}/api/v1/mcp"
RESOURCE_METADATA_PATH = "/.well-known/oauth-protected-resource/api/v1/mcp"
SCOPE = "read"
CODE_TTL = timedelta(seconds=60)
ACCESS_TTL = timedelta(hours=1)
REFRESH_TTL = timedelta(days=30)
UNCONNECTED_TTL = timedelta(hours=1)
NOTICE_TTL = timedelta(days=7)
_LOOPBACK = frozenset({"localhost", "127.0.0.1", "::1"})
_B64_43 = re.compile(r"[A-Za-z0-9_-]{43}")
_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
# One answer for every dead grant, so it never tells which check failed (P7).
_INVALID_GRANT = "The grant is invalid."

type Connection = Any  # a psycopg connection; the kernel protocols differ only in their names


def _now() -> datetime:
    return datetime.now(UTC)


class TokenError(Exception):
    """An RFC 6749 error answer: clients read it, so it is not a problem document (P7)."""

    def __init__(self, error: str, description: str | None = None) -> None:
        super().__init__(error)
        self.error = error
        self.description = description


def _invalid_grant() -> TokenError:
    return TokenError("invalid_grant", _INVALID_GRANT)


# -- the authorization request ------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AuthorizationRequest:
    client_id: str
    client_name: str
    client_host: str
    redirect_uri: str
    challenge: str
    state: str | None

    @property
    def redirect_host(self) -> str:
        return urlsplit(self.redirect_uri).netloc

    @property
    def loopback(self) -> bool:
        return urlsplit(self.redirect_uri).hostname in _LOOPBACK

    def answer(self, **values: str) -> str:
        """The redirect address carrying an answer, always with `state` and `iss`."""
        return _answer(self.redirect_uri, self.state, values)


def _answer(redirect_uri: str, state: str | None, values: Mapping[str, str]) -> str:
    parts = urlsplit(redirect_uri)
    added = dict(values)
    if state is not None:
        added["state"] = state
    added["iss"] = ISSUER
    # The address's own query stays exactly as registered (RFC 6749 3.1.2).
    query = f"{parts.query}&{urlencode(added)}" if parts.query else urlencode(added)
    return urlunsplit(parts._replace(query=query))


def _allowed_redirect(uri: str) -> bool:
    if "#" in uri or not uri or not all("!" <= c <= "~" for c in uri):
        return False
    try:
        parts = urlsplit(uri)
        parts.port  # noqa: B018 - raises for a port that is not a number
    except ValueError:
        return False
    if not parts.hostname or "@" in parts.netloc or "\\" in uri:
        return False
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in _LOOPBACK)


def redirect_matches(uri: str, listed: tuple[str, ...]) -> bool:
    """Exactly a listed address, except that a loopback address may have another port."""
    if not _allowed_redirect(uri):
        return False
    if uri in listed:
        return True
    wanted = urlsplit(uri)
    if wanted.hostname not in _LOOPBACK:
        return False
    for other in listed:
        if not _allowed_redirect(other):
            continue
        have = urlsplit(other)
        if (have.scheme, have.hostname, have.path, have.query) == (
            wanted.scheme,
            wanted.hostname,
            wanted.path,
            wanted.query,
        ):
            return True
    return False


def client_name(value: str) -> str:
    """The client's name is untrusted text: no control or formatting characters, 80 at most."""
    kept = "".join(c for c in value if not unicodedata.category(c).startswith("C"))
    return kept.strip()[:80].strip()


def _refused(problem: str, redirect_to: str | None = None) -> ProblemError:
    checks = {"problem": problem}
    if redirect_to is not None:
        checks["redirect_to"] = redirect_to
    return ProblemError(
        ErrorCode.BAD_REQUEST,
        detail="Nothing was connected. Go back to the assistant and try again.",
        checks=checks,
        headers={"Cache-Control": "no-store"},
    )


def check_request(query: str, clients: ClientMetadata) -> AuthorizationRequest:
    """Parse the page's own query string and check it. An unverified client or redirect address
    gets no address to go to; every other fault goes back to the verified one."""
    try:
        values = parse_qs(query.removeprefix("?"), keep_blank_values=True, max_num_fields=50)
    except ValueError:
        raise _refused("client_not_verified") from None

    def one(name: str) -> str | None:
        found = values.get(name, [])
        return found[0] if len(found) == 1 else None

    client_id = one("client_id")
    if client_id is None:
        raise _refused("client_not_verified")
    try:
        document: ClientDocument = clients.fetch(client_id)
    except ClientMetadataError:
        raise _refused("client_not_verified") from None
    name = client_name(document.client_name)
    if not name:
        raise _refused("client_not_verified")
    redirect_uri = one("redirect_uri")
    if redirect_uri is None or not redirect_matches(redirect_uri, document.redirect_uris):
        raise _refused("redirect_not_allowed")

    state = one("state")
    challenge = one("code_challenge")

    def fault(error: str) -> ProblemError:
        return _refused(error, _answer(redirect_uri, state, {"error": error}))

    if any(len(found) > 1 for found in values.values()):
        raise fault("invalid_request")
    if one("response_type") != "code":
        raise fault("unsupported_response_type")
    if (
        challenge is None
        or not _B64_43.fullmatch(challenge)
        or one("code_challenge_method") != "S256"
    ):
        raise fault("invalid_request")
    if values.get("scope", [SCOPE]) != [SCOPE]:
        raise fault("invalid_scope")
    if one("resource") != RESOURCE:
        raise fault("invalid_target")
    host = urlsplit(client_id).hostname or ""
    return AuthorizationRequest(client_id, name, host, redirect_uri, challenge, state)


def switched_on(connection: Connection, org_id: UUID, *, lock: bool = False) -> str:
    """The organization's name, or 403 `assistants_off` with no address to go to (P1). `lock`
    makes a concurrent switch-off wait, so it cannot miss a connection being written."""
    row = connection.execute(
        "SELECT display_name, ai_assistants FROM organization_code WHERE org_id = %s"
        + (" FOR SHARE" if lock else ""),
        (org_id,),
    ).fetchone()
    if row is None or not row[1]:
        raise ProblemError(
            ErrorCode.FORBIDDEN,
            detail="AI assistants are off for your organization.",
            checks={"problem": "assistants_off"},
        )
    return cast(str, row[0])


def consent(
    connection: Connection,
    session_id: UUID,
    org_id: UUID,
    identity_id: UUID,
    request: AuthorizationRequest,
) -> str:
    """Write an unconnected row and its one-minute code; answer the redirect address."""
    code = secrets.token_urlsafe(32)
    connection_id = uuid4()
    now = _now()
    with connection.transaction():
        switched_on(connection, org_id, lock=True)
        connection.execute(
            "INSERT INTO assistant_connection (id, org_id, identity_id, client_id, client_name, "
            "created_at) VALUES (%s, %s, %s, %s, %s, %s)",
            (connection_id, org_id, identity_id, request.client_id, request.client_name, now),
        )
        connection.execute(
            "INSERT INTO assistant_token (token_hash, connection_id, kind, created_at, "
            "expires_at, code_challenge, redirect_uri) VALUES (%s, %s, 'code', %s, %s, %s, %s)",
            (
                hash_session_token(code),
                connection_id,
                now,
                now + CODE_TTL,
                request.challenge,
                request.redirect_uri,
            ),
        )
        # The session was read before the client's server was asked, seconds ago, and a password
        # reset may have ended it since. The lock makes a revocation that starts now wait, and it
        # then deletes this row. Last, because deactivating a person locks them before their
        # sessions, and the insert above locks the person too.
        live = connection.execute(
            "SELECT 1 FROM auth_session WHERE id = %s AND org_id = %s AND revoked_at IS NULL "
            "FOR SHARE",
            (session_id, org_id),
        ).fetchone()
        if live is None:
            raise ProblemError(ErrorCode.UNAUTHORIZED)
    return request.answer(code=code)


# -- tokens -------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AssistantAccess:
    """Who a live token speaks for."""

    connection_id: UUID
    org_id: UUID
    identity_id: UUID
    client_id: str
    last_used_at: datetime | None


@dataclass(frozen=True, slots=True)
class IssuedTokens:
    access_token: str
    refresh_token: str


def _allowed(
    connection: Connection, token_hash: str, kind: str, now: datetime
) -> AssistantAccess | None:
    """P9, one query: the token is in date, the person is active and still a member, needs no
    enrolment, and the organization has assistants on and has not lost access (D-69)."""
    row = connection.execute(
        """
        SELECT c.id, c.org_id, c.identity_id, c.client_id, c.last_used_at,
               o.suspended_at, o.suspension_grace_days
          FROM assistant_token t
          JOIN assistant_connection c ON c.id = t.connection_id
          JOIN identity i ON i.id = c.identity_id AND i.status = 'active'
          JOIN identity_membership m ON m.identity_id = c.identity_id AND m.org_id = c.org_id
          JOIN organization_code o ON o.org_id = c.org_id AND o.ai_assistants
          LEFT JOIN mfa_factor f ON f.identity_id = c.identity_id
         WHERE t.token_hash = %s AND t.kind = %s AND t.expires_at > %s
           AND (i.privileged_role_grants = 0 OR f.secret_ciphertext IS NOT NULL)
        """,
        (token_hash, kind, now),
    ).fetchone()
    if row is None or access_state(row[5], row[6]) == "ended":
        return None
    return AssistantAccess(row[0], row[1], row[2], row[3], row[4])


def _token(connection: Connection, token_hash: str, kind: str) -> Any:
    return connection.execute(
        "SELECT t.used_at, t.code_challenge, t.redirect_uri, c.id, c.org_id, c.client_id "
        "FROM assistant_token t JOIN assistant_connection c ON c.id = t.connection_id "
        "WHERE t.token_hash = %s AND t.kind = %s FOR UPDATE OF c",
        (token_hash, kind),
    ).fetchone()


def _use(connection: Connection, token_hash: str, now: datetime) -> bool:
    """`used_at IS NULL` decides who wins."""
    used = connection.execute(
        "UPDATE assistant_token SET used_at = %s WHERE token_hash = %s AND used_at IS NULL",
        (now, token_hash),
    )
    return bool(used.rowcount == 1)


def _issue(connection: Connection, connection_id: UUID, now: datetime) -> IssuedTokens:
    issued = IssuedTokens(secrets.token_urlsafe(32), secrets.token_urlsafe(32))
    for token, kind, ttl in (
        (issued.access_token, "access", ACCESS_TTL),
        (issued.refresh_token, "refresh", REFRESH_TTL),
    ):
        connection.execute(
            "INSERT INTO assistant_token (token_hash, connection_id, kind, created_at, "
            "expires_at) VALUES (%s, %s, %s, %s, %s)",
            (hash_session_token(token), connection_id, kind, now, now + ttl),
        )
    return issued


def _sweep(connection: Connection, now: datetime) -> None:
    connection.execute(
        "DELETE FROM assistant_connection WHERE id IN (SELECT id FROM assistant_connection "
        "WHERE connected_at IS NULL AND created_at < %s LIMIT 100 FOR UPDATE SKIP LOCKED)",
        (now - UNCONNECTED_TTL,),
    )
    # 30 days unused ends a connection (P6): no token left that could still act.
    unused = connection.execute(
        "DELETE FROM assistant_connection WHERE id IN (SELECT c.id FROM assistant_connection c "
        "WHERE c.connected_at IS NOT NULL AND NOT EXISTS (SELECT 1 FROM assistant_token t "
        "WHERE t.connection_id = c.id AND t.used_at IS NULL AND t.expires_at > %s) "
        "LIMIT 100 FOR UPDATE SKIP LOCKED) RETURNING org_id, id, client_id, connected_at",
        (now,),
    ).fetchall()
    audit_ended_connections(connection, unused)
    connection.execute(
        "DELETE FROM assistant_token WHERE token_hash IN (SELECT token_hash FROM assistant_token "
        "WHERE created_at < %s AND (used_at IS NOT NULL OR expires_at < %s) "
        "LIMIT 100 FOR UPDATE SKIP LOCKED)",
        (now - REFRESH_TTL, now),
    )


def exchange_code(
    connection: Connection, code: str, client_id: str, redirect_uri: str, verifier: str
) -> IssuedTokens:
    token_hash = _hash(code)
    now = _now()
    with connection.transaction():
        _sweep(connection, now)
    issued = None
    with connection.transaction():
        # The person before the connection, the order in which deactivating a person takes them:
        # the email written below locks the person too, and the other order can deadlock.
        connection.execute(
            "SELECT 1 FROM identity WHERE id = (SELECT c.identity_id FROM assistant_token t "
            "JOIN assistant_connection c ON c.id = t.connection_id "
            "WHERE t.token_hash = %s AND t.kind = 'code') FOR KEY SHARE",
            (token_hash,),
        )
        row = _token(connection, token_hash, "code")
        if row is None:
            raise _invalid_grant()
        used_at, challenge, stored_redirect, connection_id, org_id, stored_client = row
        if used_at is None:
            access = _allowed(connection, token_hash, "code", now)
            if (
                access is None
                or stored_client != client_id
                or stored_redirect != redirect_uri
                or not _proves(verifier, challenge)
            ):
                raise _invalid_grant()
            if _use(connection, token_hash, now):
                issued = _issue(connection, connection_id, now)
                _connected(connection, access, now)
        if issued is None:
            _end_reused(connection, connection_id, org_id)
    if issued is None:  # outside the transaction, so the deletion stays
        raise _invalid_grant()
    return issued


def refresh(connection: Connection, token: str, client_id: str) -> IssuedTokens:
    token_hash = _hash(token)
    now = _now()
    with connection.transaction():
        _sweep(connection, now)
    issued = None
    with connection.transaction():
        row = _token(connection, token_hash, "refresh")
        if row is None:
            raise _invalid_grant()
        used_at, _, _, connection_id, org_id, stored_client = row
        if used_at is None:
            if (
                stored_client != client_id
                or _allowed(connection, token_hash, "refresh", now) is None
            ):
                raise _invalid_grant()
            if _use(connection, token_hash, now):
                issued = _issue(connection, connection_id, now)
        if issued is None:
            _end_reused(connection, connection_id, org_id)
    if issued is None:
        raise _invalid_grant()
    return issued


def revoke_token(connection: Connection, token: str, client_id: str) -> None:
    """A live access or refresh token of this client ends its whole connection; anything else
    changes nothing."""
    with connection.transaction():
        row = connection.execute(
            "SELECT c.id, c.org_id, c.identity_id FROM assistant_token t "
            "JOIN assistant_connection c ON c.id = t.connection_id "
            "WHERE t.token_hash = %s AND t.kind IN ('access', 'refresh') AND t.used_at IS NULL "
            "AND t.expires_at > %s AND c.client_id = %s FOR UPDATE OF c",
            (_hash(token), _now(), client_id),
        ).fetchone()
        if row is not None:
            set_local_org(connection, row[1])
            _disconnect(connection, row[1], row[0], AuditActor(ActorKind.USER, row[2]))


def live_access(connection: Connection, token: str) -> AssistantAccess | None:
    """P9 and P10 for one bearer use; `last_used_at` is written at most once an hour."""
    now = _now()
    with connection.transaction():
        access = _allowed(connection, _hash(token), "access", now)
        if access is not None and (
            access.last_used_at is None or now - access.last_used_at >= timedelta(hours=1)
        ):
            connection.execute(
                "UPDATE assistant_connection SET last_used_at = %s WHERE org_id = %s AND id = %s",
                (now, access.org_id, access.connection_id),
            )
    return access


def _hash(token: str) -> str:
    # Our tokens are ASCII; anything else simply matches nothing.
    return hash_session_token(token) if token.isascii() else ""


def _proves(verifier: str, challenge: str) -> bool:
    if not _VERIFIER.fullmatch(verifier):
        return False
    digest = base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest())
    return hmac.compare_digest(digest.decode("ascii").rstrip("="), challenge)


def _connected(connection: Connection, access: AssistantAccess, now: datetime) -> None:
    """First use of the code: the connection now exists, is audited and is emailed about."""
    row = connection.execute(
        "UPDATE assistant_connection SET connected_at = %s WHERE org_id = %s AND id = %s "
        "RETURNING client_name",
        (now, access.org_id, access.connection_id),
    ).fetchone()
    name = cast(str, row[0])
    host = urlsplit(access.client_id).hostname or ""
    email = connection.execute(
        "SELECT email FROM identity WHERE id = %s", (access.identity_id,)
    ).fetchone()[0]
    set_local_org(connection, access.org_id)
    # Audit first: the identity-scoped outbox write leaves the tenant setting behind.
    audit_event(
        connection,
        Scope(access.org_id),
        actor=AuditActor(ActorKind.USER, access.identity_id),
        action="assistant.connected",
        target_type="assistant_connection",
        target_id=access.connection_id,
        after={"client_host": host},
    )
    IdentityOutboxStore(connection, access.identity_id).add_email(
        to=email,
        template="assistant-connected-v1",
        subject="XLR8 FLO: AI Assistant Connected",  # kernel cannot import the catalogue
        context={"client_name": name, "client_host": host, "sign_in_url": f"{APP_ORIGIN}/sign-in"},
        idempotency_key=f"assistant-connected:{access.connection_id}",
        created_at=now,
        expires_at=now + NOTICE_TTL,
    )


def _end_reused(connection: Connection, connection_id: UUID, org_id: UUID) -> None:
    """A second use of a code or refresh token means somebody else holds it (P6)."""
    set_local_org(connection, org_id)
    _disconnect(connection, org_id, connection_id, AuditActor(ActorKind.SYSTEM))


def _disconnect(
    connection: Connection, org_id: UUID, connection_id: UUID, actor: AuditActor
) -> bool:
    """Delete one connection of `org_id` and audit it, inside that tenant's transaction."""
    row = connection.execute(
        "DELETE FROM assistant_connection WHERE org_id = %s AND id = %s "
        "RETURNING client_id, connected_at",
        (org_id, connection_id),
    ).fetchone()
    if row is None:
        return False
    if row[1] is not None:
        audit_event(
            connection,
            Scope(org_id),
            actor=actor,
            action="assistant.disconnected",
            target_type="assistant_connection",
            target_id=connection_id,
            after={"client_host": urlsplit(row[0]).hostname or ""},
        )
    return True


# -- the lists and the off switch ---------------------------------------------------------------

# Listed while it can still act: connected, and its refresh token is unused and in date.
_LISTED = """
  FROM assistant_connection c JOIN identity i ON i.id = c.identity_id
 WHERE c.org_id = %s AND c.connected_at IS NOT NULL
   AND EXISTS (SELECT 1 FROM assistant_token t WHERE t.connection_id = c.id
               AND t.kind = 'refresh' AND t.used_at IS NULL AND t.expires_at > now())
"""


def list_connections(
    connection: Connection, org_id: UUID, identity_id: UUID | None = None
) -> list[dict[str, object]]:
    """One organization's connections; one person's when `identity_id` is given."""
    rows = connection.execute(
        "SELECT c.id, COALESCE(i.display_name, i.email), c.client_name, c.client_id, "
        "c.created_at, c.last_used_at"
        + _LISTED
        + " AND (%s::uuid IS NULL OR c.identity_id = %s) ORDER BY c.created_at DESC, c.id",
        (org_id, identity_id, identity_id),
    ).fetchall()
    return [
        {
            "id": row[0],
            "person": row[1],
            "client_name": row[2],
            "client_host": urlsplit(row[3]).hostname or "",
            "created_at": row[4],
            "last_used_at": row[5],
        }
        for row in rows
    ]


def disconnect(
    connection: Connection,
    org_id: UUID,
    connection_id: UUID,
    actor_id: UUID,
    *,
    own_only: bool,
) -> None:
    """Somebody else's or another organization's id is 404."""
    with tenant_transaction(connection, Scope(org_id)):
        owned = connection.execute(
            "SELECT 1 FROM assistant_connection WHERE org_id = %s AND id = %s "
            "AND (%s::uuid IS NULL OR identity_id = %s)",
            (org_id, connection_id, actor_id if own_only else None, actor_id if own_only else None),
        ).fetchone()
        if owned is None or not _disconnect(
            connection, org_id, connection_id, AuditActor(ActorKind.USER, actor_id)
        ):
            raise ProblemError(ErrorCode.NOT_FOUND)


def is_switched_on(connection: Connection, org_id: UUID) -> bool:
    row = connection.execute(
        "SELECT ai_assistants FROM organization_code WHERE org_id = %s", (org_id,)
    ).fetchone()
    return row is not None and bool(row[0])


def set_switch(connection: Connection, org_id: UUID, actor_id: UUID, enabled: bool) -> None:
    """Off deletes all of the organization's connections in the same transaction (P1)."""
    with tenant_transaction(connection, Scope(org_id)):
        row = connection.execute(
            "SELECT ai_assistants FROM organization_code WHERE org_id = %s FOR UPDATE", (org_id,)
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        connection.execute(
            "UPDATE organization_code SET ai_assistants = %s WHERE org_id = %s", (enabled, org_id)
        )
        if not enabled:
            ended = connection.execute(
                "DELETE FROM assistant_connection WHERE org_id = %s "
                "RETURNING org_id, id, client_id, connected_at",
                (org_id,),
            ).fetchall()
            audit_ended_connections(connection, ended)
        audit_event(
            connection,
            Scope(org_id),
            actor=AuditActor(ActorKind.USER, actor_id),
            action="organization.ai_assistants_changed",
            target_type="organization",
            target_id=org_id,
            before={"enabled": bool(row[0])},
            after={"enabled": enabled},
        )
