"""Sign in with Google (E30-S08): authorization code with state, nonce and PKCE.

The account key is Google's `sub`, never the email address. Nothing here grants a role, and no
round trip to Google counts as recent authentication (packet P7).
"""

from __future__ import annotations

import base64
import json
import secrets
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import cast
from urllib.parse import urlencode
from uuid import UUID, uuid4

from flo.kernel.audit.writer import ActorKind, AuditActor, AuditConnection, audit_event
from flo.kernel.config import Settings
from flo.kernel.email import APP_ORIGIN
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity.port import IdentityId
from flo.kernel.identity.reset import ResetConnection
from flo.kernel.outbox import IdentityOutboxStore
from flo.kernel.outbox.store import OutboxConnection
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction

AUTHORIZATION_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
ISSUERS = frozenset({"https://accounts.google.com", "accounts.google.com"})
REDIRECT_URI = f"{APP_ORIGIN}/api/v1/auth/google/callback"
LOGIN_TTL = timedelta(minutes=10)
NOTICE_TTL = timedelta(days=7)
CLOCK_SKEW_SECONDS = 60
TIMEOUT_SECONDS = 10.0

# (url, form body, timeout) -> (status, body)
type TokenRequester = Callable[[str, bytes, float], tuple[int, bytes]]


class GoogleError(Exception):
    """A refused round trip. `check` names what failed and carries no value from Google."""

    def __init__(self, check: str) -> None:
        super().__init__(check)
        self.check = check


@dataclass(frozen=True, slots=True)
class LoginAttempt:
    purpose: str
    identity_id: IdentityId | None
    nonce: str
    code_verifier: str
    state_hash: str


@dataclass(frozen=True, slots=True)
class GoogleClaims:
    subject: str
    email: str
    authoritative: bool
    name: str


@dataclass(frozen=True, slots=True)
class VerifiedTrial:
    """A Google person waiting at the company step of a trial (E30-S09 P2)."""

    state_hash: str
    subject: str
    email: str
    full_name: str


def sweep_expired(connection: ResetConnection, now: datetime) -> None:
    """Drop expired attempts, and with them the name, address and `sub` of an abandoned trial."""

    # ponytail: 100 rows a call; add a per-client start window if the table grows.
    connection.execute(
        "DELETE FROM oidc_login WHERE state_hash IN (SELECT state_hash FROM oidc_login "
        "WHERE expires_at < %s LIMIT 100 FOR UPDATE SKIP LOCKED)",
        (now,),
    )


def create_google_identity(connection: ResetConnection, email: str, subject: str) -> IdentityId:
    """A new person with no password whose only way in is this `sub` (E30-S09 P1)."""

    identity_id = IdentityId(uuid4())
    connection.execute(
        "INSERT INTO identity (id, email, password_hash) VALUES (%s, %s, NULL)",
        (identity_id, email.casefold()),
    )
    connection.execute(
        "INSERT INTO identity_external (id, identity_id, provider, subject) "
        "VALUES (%s, %s, 'google', %s)",
        (uuid4(), identity_id, subject),
    )
    return identity_id


def google_is_authoritative(email: str, email_verified: object, hd: object) -> bool:
    """Whether Google itself vouches for the address (a Gmail or a Workspace account)."""

    if email_verified is not True and email_verified != "true":
        return False
    local, separator, domain = email.casefold().rpartition("@")
    if not (local and separator and domain):
        return False
    return domain == "gmail.com" or (isinstance(hd, str) and hd.casefold() == domain)


def post_form(url: str, body: bytes, timeout_seconds: float) -> tuple[int, bytes]:
    request = urllib.request.Request(  # noqa: S310 - the URL is a constant https address
        url,
        data=body,
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout_seconds) as response:  # noqa: S310
            return response.status, response.read()
    except urllib.error.HTTPError as error:
        return error.code, error.read()


def _digest(value: str) -> str:
    return sha256(value.encode("utf-8"), usedforsecurity=True).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _utc_now() -> datetime:
    return datetime.now(UTC)


class GoogleSignIn:
    """The login rows, the token exchange and the link between an identity and a `sub`."""

    def __init__(
        self,
        connection: ResetConnection,
        settings: Settings,
        *,
        requester: TokenRequester = post_form,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._connection = connection
        self._settings = settings
        self._requester = requester
        self._clock = clock

    def start(self, purpose: str, identity_id: IdentityId | None) -> tuple[str, str]:
        """Store one attempt and return (Google's address, the browser's secret)."""

        state, browser, nonce = (secrets.token_urlsafe(32) for _ in range(3))
        verifier = secrets.token_urlsafe(48)
        now = self._clock()
        with self._connection.transaction():
            # Rows are swept by later starts and the daily trial job; starts are limited only by
            # failures (E30-S08 P11).
            sweep_expired(self._connection, now)
            self._connection.execute(
                "INSERT INTO oidc_login (state_hash, browser_hash, nonce, code_verifier, "
                "purpose, identity_id, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s)",
                (
                    _digest(state),
                    _digest(browser),
                    nonce,
                    verifier,
                    purpose,
                    identity_id,
                    now + LOGIN_TTL,
                ),
            )
        query = urlencode(
            {
                "client_id": self._settings.google_client_id,
                "redirect_uri": REDIRECT_URI,
                "response_type": "code",
                "scope": "openid email profile",
                "state": state,
                "nonce": nonce,
                "code_challenge": _b64(sha256(verifier.encode("ascii")).digest()),
                "code_challenge_method": "S256",
                "prompt": "select_account",
            }
        )
        return f"{AUTHORIZATION_URL}?{query}", browser

    def consume(self, state: str, browser: str) -> LoginAttempt:
        """Use a row once. The single UPDATE lets exactly one of two callbacks win, and the
        wrong browser leaves the row alone."""

        now = self._clock()
        row = self._connection.execute(
            "UPDATE oidc_login SET used_at = %s WHERE state_hash = %s AND browser_hash = %s "
            "AND used_at IS NULL AND expires_at > %s "
            "RETURNING purpose, identity_id, nonce, code_verifier",
            (now, _digest(state), _digest(browser), now),
        ).fetchone()
        if row is None:
            raise GoogleError("state")
        return LoginAttempt(
            cast(str, row[0]),
            None if row[1] is None else IdentityId(cast(UUID, row[1])),
            cast(str, row[2]),
            cast(str, row[3]),
            _digest(state),
        )

    def hold_for_company(
        self, attempt: LoginAttempt, subject: str, email: str, full_name: str
    ) -> None:
        """Keep who Google says this is, for ten minutes, until the company is named."""

        now = self._clock()
        self._connection.execute(
            "UPDATE oidc_login SET subject = %s, email = %s, full_name = %s, verified_at = %s, "
            "expires_at = %s WHERE state_hash = %s",
            (subject, email, full_name, now, now + LOGIN_TTL, attempt.state_hash),
        )

    def verified_trial(self, browser: str, *, lock: bool = False) -> VerifiedTrial | None:
        """This browser's live, verified, unfinished trial attempt. `lock` holds it to commit."""

        row = self._connection.execute(
            "SELECT state_hash, subject, email, full_name FROM oidc_login "
            "WHERE browser_hash = %s AND purpose = 'trial' AND verified_at IS NOT NULL "
            "AND completed_at IS NULL AND expires_at > %s ORDER BY verified_at DESC LIMIT 1"
            + (" FOR UPDATE" if lock else ""),
            (_digest(browser), self._clock()),
        ).fetchone()
        return None if row is None else VerifiedTrial(*cast(tuple[str, str, str, str], tuple(row)))

    def finish_trial(self, state_hash: str) -> None:
        """Use the attempt up and forget the person on it."""

        self._connection.execute(
            "UPDATE oidc_login SET completed_at = %s, subject = NULL, email = NULL, "
            "full_name = NULL WHERE state_hash = %s",
            (self._clock(), state_hash),
        )

    def exchange(self, code: str, attempt: LoginAttempt) -> GoogleClaims:
        """Trade the code at Google's token endpoint and check the ID token's claims."""

        secret = self._settings.google_client_secret
        client_id = self._settings.google_client_id
        if not code or secret is None or client_id is None:
            raise GoogleError("code")
        body = urlencode(
            {
                "code": code,
                "client_id": client_id,
                "client_secret": secret.get_secret_value(),
                "redirect_uri": REDIRECT_URI,
                "grant_type": "authorization_code",
                "code_verifier": attempt.code_verifier,
            }
        ).encode("ascii")
        try:
            status, response = self._requester(TOKEN_URL, body, TIMEOUT_SECONDS)
        except (TimeoutError, urllib.error.URLError, OSError):
            raise GoogleError("token_request") from None
        if status != 200:
            raise GoogleError("token_status")
        # ponytail: no signature check, because the token comes straight from Google's token
        # endpoint over verified TLS with our client secret. A token that ever arrives another
        # way (from the browser, a webhook) needs one first.
        try:
            payload = json.loads(response)["id_token"].split(".")[1]
            claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        except (ValueError, KeyError, TypeError, IndexError, AttributeError):
            raise GoogleError("token_format") from None
        if not isinstance(claims, Mapping):
            raise GoogleError("token_format")
        return self._checked(claims, attempt.nonce, client_id)

    def _checked(self, claims: Mapping[str, object], nonce: str, client_id: str) -> GoogleClaims:
        now = self._clock().timestamp()
        issuer, expires, issued = claims.get("iss"), claims.get("exp"), claims.get("iat")
        subject, email = claims.get("sub"), claims.get("email")
        if not isinstance(issuer, str) or issuer not in ISSUERS:
            raise GoogleError("iss")
        if claims.get("aud") != client_id:
            raise GoogleError("aud")
        if claims.get("nonce") != nonce:
            raise GoogleError("nonce")
        if not isinstance(expires, int | float) or not expires > now:
            raise GoogleError("exp")
        # One positive range, so that NaN (which json.loads accepts) is refused.
        if not isinstance(issued, int | float) or not (
            now - LOGIN_TTL.total_seconds() <= issued <= now + CLOCK_SKEW_SECONDS
        ):
            raise GoogleError("iat")
        if not isinstance(subject, str) or not 0 < len(subject) <= 255:
            raise GoogleError("sub")
        address = email if isinstance(email, str) else ""
        name = claims.get("name")
        return GoogleClaims(
            subject,
            address,
            google_is_authoritative(address, claims.get("email_verified"), claims.get("hd")),
            name if isinstance(name, str) else "",
        )

    def identity_for(self, subject: str) -> IdentityId | None:
        row = self._connection.execute(
            "UPDATE identity_external SET last_used_at = %s WHERE provider = 'google' "
            "AND subject = %s AND identity_id IN "
            "(SELECT id FROM identity WHERE status = 'active') RETURNING identity_id",
            (self._clock(), subject),
        ).fetchone()
        return None if row is None else IdentityId(cast(UUID, row[0]))

    def address_in_use(self, email: str) -> bool:
        return (
            self._connection.execute(
                "SELECT 1 FROM identity WHERE email = %s AND status = 'active'",
                (email.casefold(),),
            ).fetchone()
            is not None
        )

    def address_known(self, email: str) -> bool:
        """Any identity, active or not (E30-S09 P2)."""

        return (
            self._connection.execute(
                "SELECT 1 FROM identity WHERE lower(email) = %s", (email,)
            ).fetchone()
            is not None
        )

    def connected(self, identity_id: IdentityId) -> bool:
        return (
            self._connection.execute(
                "SELECT 1 FROM identity_external WHERE identity_id = %s AND provider = 'google'",
                (identity_id,),
            ).fetchone()
            is not None
        )

    def link(self, identity_id: IdentityId, org_id: UUID, subject: str) -> None:
        """Connect a `sub`; a repeat of the same link changes nothing."""

        with tenant_transaction(cast(RlsSession, self._connection), Scope(org_id)):
            email, _ = self._locked_identity(identity_id)
            external_id = uuid4()
            inserted = self._connection.execute(
                "INSERT INTO identity_external (id, identity_id, provider, subject, created_at) "
                "VALUES (%s, %s, 'google', %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                (external_id, identity_id, subject, self._clock()),
            ).fetchone()
            if inserted is None:
                same = self._connection.execute(
                    "SELECT 1 FROM identity_external WHERE identity_id = %s "
                    "AND provider = 'google' AND subject = %s",
                    (identity_id, subject),
                ).fetchone()
                if same is None:
                    raise GoogleError("subject_taken")
                return
            self._record(
                identity_id,
                org_id,
                email,
                action="identity.google_connect",
                template="google-connected-v1",
                subject="XLR8 FLO: Google Sign-In Connected",  # kernel cannot import the catalogue
                key=f"google-connected:{external_id}",
            )

    def disconnect(self, identity_id: IdentityId, org_id: UUID) -> None:
        with tenant_transaction(cast(RlsSession, self._connection), Scope(org_id)):
            email, has_password = self._locked_identity(identity_id)
            row = self._connection.execute(
                "SELECT id FROM identity_external WHERE identity_id = %s AND provider = 'google'",
                (identity_id,),
            ).fetchone()
            if row is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            if not has_password:
                raise ProblemError(
                    ErrorCode.CONFLICT,
                    detail="Set a password before disconnecting Google. Nothing was changed.",
                    checks={"problem": "last_sign_in_method"},
                )
            self._connection.execute("DELETE FROM identity_external WHERE id = %s", (row[0],))
            self._record(
                identity_id,
                org_id,
                email,
                action="identity.google_disconnect",
                template="google-disconnected-v1",
                subject="XLR8 FLO: Google Sign-In Disconnected",
                key=f"google-disconnected:{row[0]}",
            )

    def _locked_identity(self, identity_id: IdentityId) -> tuple[str, bool]:
        row = self._connection.execute(
            "SELECT email, password_hash IS NOT NULL FROM identity "
            "WHERE id = %s AND status = 'active' FOR UPDATE",
            (identity_id,),
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.UNAUTHORIZED)
        return cast(str, row[0]), bool(row[1])

    def _record(
        self,
        identity_id: IdentityId,
        org_id: UUID,
        email: str,
        *,
        action: str,
        template: str,
        subject: str,
        key: str,
    ) -> None:
        # Audit first: the identity-scoped outbox write leaves the tenant setting behind.
        audit_event(
            cast(AuditConnection, self._connection),
            Scope(org_id),
            actor=AuditActor(ActorKind.USER, identity_id),
            action=action,
            target_type="identity",
            target_id=identity_id,
        )
        now = self._clock()
        IdentityOutboxStore(cast(OutboxConnection, self._connection), identity_id).add_email(
            to=email,
            template=template,
            subject=subject,
            context={"sign_in_url": f"{APP_ORIGIN}/sign-in"},
            idempotency_key=key,
            created_at=now,
            expires_at=now + NOTICE_TTL,
        )
