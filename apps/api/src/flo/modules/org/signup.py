"""Self-serve signup: a pending request until the emailed link is clicked (E18-S02)."""

from __future__ import annotations

import contextlib
import hmac
import logging
import math
import re
import secrets
import unicodedata
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from typing import Literal, cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.email import APP_ORIGIN
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.identity import (
    IdentityAlreadyExistsError,
    IdentityConnection,
    IdentityId,
    PolicyViolation,
    build_local_identity_provider,
)
from flo.kernel.identity.google import GoogleSignIn
from flo.kernel.identity.policy import PASSWORD_MAXIMUM, is_disposable_domain
from flo.kernel.identity.reset import ResetConnection
from flo.kernel.outbox import IdentityOutboxStore, SignupOutboxStore
from flo.kernel.outbox.store import IdentityInactive, OutboxConnection
from flo.kernel.session.store import hash_session_token
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.identity.service import set_initial_display_name
from flo.modules.notifications.service import subject_for
from flo.modules.org.bootstrap import BootstrapConflict, OrgCodeTaken, bootstrap
from flo.modules.org.schemas import (
    SignupGoogleRequest,
    SignupRequest,
    SignupVerifyRequest,
)
from flo.modules.org.trial import TRIAL_DAYS

VERIFY_TEMPLATE = "signup-verify-v1"
EXISTING_TEMPLATE = "signup-existing-v1"
LINK_INVALID_DETAIL = (
    "The verification link is invalid, expired, or has already been used. "
    "No account was created. Sign up again to receive a new link."
)
_CODE_ATTEMPTS = 5
_MAX_TOKENS = 5
_MIN_LINK_LIFE = timedelta(hours=1)
_BASE32 = "ABCDEFGHIJKLMNOPQRSTUVWXYZ234567"
_LOCAL_PART = re.compile(r'[^\s@,;:<>()\[\]\\"\x00-\x1f\x7f-\x9f\ud800-\udfff]+')
_DOMAIN = re.compile(r"(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z0-9-]{2,63}")
_PASSWORD_MESSAGES = {
    PolicyViolation.TOO_SHORT: "Use at least 15 characters.",
    PolicyViolation.TOO_LONG: f"Use at most {PASSWORD_MAXIMUM} characters.",
    PolicyViolation.COMPROMISED: (
        "This password is too common or has appeared in a breach. Choose another."
    ),
}
_logger = logging.getLogger(__name__)

type Kind = Literal["signup", "resend", "verify"]
type Connection = psycopg.Connection[tuple[object, ...]]


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _key(dimension: str, value: str) -> str:
    return sha256(f"{dimension}:{value}".encode(errors="surrogatepass")).hexdigest()


def link_invalid() -> ProblemError:
    return ProblemError(
        ErrorCode.BAD_REQUEST,
        detail=LINK_INVALID_DETAIL,
        checks={"problem": "verification_link_invalid"},
    )


def normalize_email(value: str) -> str | None:
    """Casefolded, ASCII-domain address, or None when it is not one."""

    email = value.strip().casefold()
    local, at, domain = email.partition("@")
    if not at or not 3 <= len(email) <= 254 or _LOCAL_PART.fullmatch(local) is None:
        return None
    try:
        ascii_domain = domain.removesuffix(".").encode("idna").decode("ascii")
    except UnicodeError:
        return None
    return f"{local}@{ascii_domain}" if _DOMAIN.fullmatch(ascii_domain) else None


def _name(value: str) -> str | None:
    trimmed = value.strip()
    printable = not any(unicodedata.category(c) in ("Cc", "Cs") for c in trimmed)
    return trimmed if 1 <= len(trimmed) <= 120 and printable else None


def _suffix() -> str:
    return "".join(secrets.choice(_BASE32) for _ in range(4))


def google_name(name: str, email: str) -> str:
    """Google's name when it is usable, else the part of the address before the `@`."""

    return _name(name) or email.partition("@")[0][:120]


def _claim_hashes(settings: Settings, email: str, subject: str | None) -> tuple[str, str | None]:
    key = settings.mfa_encryption_key
    if key is None or not key.get_secret_value():
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE)
    secret = key.get_secret_value().encode()

    def keyed(value: str) -> str:
        return hmac.new(secret, value.encode(errors="surrogatepass"), sha256).hexdigest()

    return (
        keyed(f"trial-claim:email:{email}"),
        None if subject is None else keyed(f"trial-claim:google:{subject}"),
    )


def trial_claimed(
    connection: Connection, settings: Settings, email: str, subject: str | None
) -> bool:
    """Whether this address or Google account has had its trial. `email` is normalized."""

    email_hash, subject_hash = _claim_hashes(settings, email, subject)
    return (
        connection.execute(
            "SELECT 1 FROM trial_claim WHERE email_hash = %s OR subject_hash = %s",
            (email_hash, subject_hash),
        ).fetchone()
        is not None
    )


def organization_code(company: str) -> str:
    """A readable, random-suffixed code satisfying bootstrap's pattern."""

    stem = re.sub(r"[^A-Z0-9]+", "-", company.upper()).strip("-")
    if not stem[:1].isalpha():
        stem = f"ORG-{stem}" if stem else "ORG"
    return f"{stem[:27].rstrip('-')}-{_suffix()}"


def _invalid(*errors: tuple[str, str]) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        errors=tuple(ProblemFieldError(field=f, message=m) for f, m in errors),
    )


class _Refused(Exception):
    """The address is already registered: keep nothing, burn the link."""


class _Used(Exception):
    """This person has had a trial: keep nothing, burn the attempt."""


_TRIAL_REFUSALS = {
    "account_exists": "An account with this email address already exists. Sign in instead.",
    "trial_already_used": (
        "A trial has already been used for this Google account or email address. "
        "Nothing was created."
    ),
}


class SignupService:
    def __init__(
        self,
        connection: Connection,
        settings: Settings,
        *,
        clock: Callable[[], datetime] = _utc_now,
    ) -> None:
        self._connection = connection
        self._settings = settings
        self._clock = clock
        self._ttl = timedelta(seconds=settings.signup_token_ttl_seconds)
        self.google = GoogleSignIn(cast(ResetConnection, connection), settings, clock=clock)

    def throttle(self, kind: Kind, client: str, email: object = None) -> bool:
        """Count this request. Raise for a network limit; True means silently drop it."""

        settings = self._settings
        now = self._clock()
        window = timedelta(seconds=settings.signup_rate_window_seconds)
        rows: list[tuple[str, str, int]] = []
        if kind == "signup":
            rows.append(("ip", client, settings.signup_ip_limit))
            sent = email.strip().casefold() if isinstance(email, str) else ""
            _, at, domain = sent.rpartition("@")
            if at and (domain := domain.rstrip(".")):
                rows.append(("domain", domain, settings.signup_domain_limit))
            # Counted even when blank or not a string, or invalid spam skips this bucket.
            rows.append(("email", sent, settings.signup_email_limit))
        elif kind == "resend":
            rows.append(("resend_ip", client, settings.signup_ip_limit))
        else:
            rows.append(("verify_ip", client, settings.signup_verify_ip_limit))

        over: list[tuple[str, str, datetime]] = []
        conn = self._connection
        with conn.transaction():
            keyed = sorted(
                (dimension, _key(dimension, value), limit) for dimension, value, limit in rows
            )
            for dimension, key_hash, limit in keyed:
                conn.execute(
                    "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
                    (f"signup-rate:{dimension}:{key_hash}",),
                )
                conn.execute(
                    "INSERT INTO signup_rate_limit (dimension, key_hash, occurred_at) "
                    "VALUES (%s, %s, %s)",
                    (dimension, key_hash, now),
                )
                count, oldest = cast(
                    tuple[int, datetime],
                    conn.execute(
                        "SELECT count(*), min(occurred_at) FROM signup_rate_limit "
                        "WHERE dimension = %s AND key_hash = %s AND occurred_at > %s",
                        (dimension, key_hash, now - window),
                    ).fetchone(),
                )
                if count > limit:
                    over.append((dimension, key_hash, oldest))
            if kind == "signup":
                self._sweep(now, window)

        for dimension, key_hash, _ in over:
            _logger.info("signup.limited kind=%s key_prefix=%s", dimension, key_hash[:8])
        blocking = [oldest for dimension, _, oldest in over if dimension != "email"]
        if blocking:
            if kind == "verify":
                raise link_invalid()
            wait = max(math.ceil((oldest + window - now).total_seconds()) for oldest in blocking)
            raise ProblemError(
                ErrorCode.TOO_MANY_REQUESTS, headers={"Retry-After": str(max(wait, 1))}
            )
        return bool(over)

    async def request(self, body: SignupRequest) -> None:
        """Start a pending signup, or re-send its link; an existing account gets the same work."""

        full_name, company = _name(body.full_name), _name(body.company)
        email = normalize_email(body.email)
        errors: list[tuple[str, str]] = []
        if full_name is None:
            errors.append(("full_name", "Enter your full name."))
        if company is None:
            errors.append(("company", "Enter your company name."))
        if email is None:
            errors.append(("email", "Enter a valid work email."))
        elif is_disposable_domain(email.rpartition("@")[2]):
            errors.append(
                (
                    "email",
                    "Use your work email. We cannot create accounts for this email provider.",
                )
            )
        if errors or full_name is None or company is None or email is None:
            raise _invalid(*errors)

        now = self._clock()
        conn = self._connection
        with conn.transaction():
            self._lock_email(email)
            identity = conn.execute(
                "SELECT id, status, email FROM identity WHERE lower(email) = %s", (email,)
            ).fetchone()
            if identity is not None:
                if identity[1] == "active":
                    self._notify_existing(cast(UUID, identity[0]), cast(str, identity[2]), now)
            else:
                live = conn.execute(
                    "SELECT id, expires_at, last_sent_at FROM signup_request WHERE email = %s "
                    "AND verified_at IS NULL AND superseded_at IS NULL FOR UPDATE",
                    (email,),
                ).fetchone()
                if live is None:
                    self._create_pending(email, full_name, company, now)
                else:
                    request_id, expires_at, last_sent_at = cast(
                        tuple[UUID, datetime, datetime], live
                    )
                    if expires_at <= now:
                        self._supersede(request_id, now)
                        self._create_pending(email, full_name, company, now)
                    else:
                        # A repeat submission never replaces a live request or its links.
                        self._add_link(request_id, expires_at, last_sent_at, email, now)
        _logger.info("signup.requested")

    def resend(self, value: str) -> None:
        """Add one more link at most once per interval; earlier links stay valid."""

        email = normalize_email(value)
        if email is None:
            return
        now = self._clock()
        conn = self._connection
        with conn.transaction():
            self._lock_email(email)
            row = conn.execute(
                "SELECT id, expires_at, last_sent_at FROM signup_request WHERE email = %s "
                "AND verified_at IS NULL AND superseded_at IS NULL AND expires_at > %s "
                "FOR UPDATE",
                (email, now),
            ).fetchone()
            if row is not None:
                request_id, expires_at, last_sent_at = cast(tuple[UUID, datetime, datetime], row)
                self._add_link(request_id, expires_at, last_sent_at, email, now)

    async def verify(self, body: SignupVerifyRequest) -> None:
        """Set the link holder's password, consume the request once and provision the tenant."""

        token, password = body.token, body.password
        if not token or not token.isascii():
            raise link_invalid()
        # Everything that can answer 422 runs before the token is looked up: no oracle, and
        # the link survives a correction.
        if body.accept_terms is not True:
            raise _invalid(("accept_terms", "Agree to continue."))
        provider = await build_local_identity_provider(
            cast(IdentityConnection, self._connection), self._settings
        )
        if any(unicodedata.category(c) == "Cs" for c in password):
            # A lone surrogate cannot be encoded, so it can be neither checked nor hashed.
            raise _invalid(("password", "Enter a valid password."))
        if violations := provider.verify_password_policy(password).violations:
            raise _invalid(("password", _PASSWORD_MESSAGES[violations[0]]))
        # Hashed before the token lookup, so valid and invalid tokens cost the same.
        password_hash = await provider.hash_new_password(password)
        now = self._clock()
        conn = self._connection
        request_id: UUID | None = None
        try:
            with conn.transaction():
                row = conn.execute(
                    """
                    WITH live AS (
                        SELECT r.id FROM signup_token t
                          JOIN signup_request r ON r.id = t.request_id
                         WHERE t.token_hash = %s AND t.expires_at > %s
                           AND r.verified_at IS NULL AND r.superseded_at IS NULL
                           AND r.expires_at > %s
                           FOR UPDATE OF r
                    )
                    UPDATE signup_request r SET verified_at = %s, accepted_at = %s
                      FROM live WHERE r.id = live.id
                    RETURNING r.id, r.email, r.full_name, r.company, r.terms_version,
                              r.accepted_at
                    """,
                    (hash_session_token(token), now, now, now, now),
                ).fetchone()
                if row is None:
                    raise link_invalid()
                request_id, email, full_name, company, terms, accepted_at = cast(
                    tuple[UUID, str, str, str, str, datetime], row
                )
                org_id = await self._provision(company, email, password_hash=password_hash)
                if self._settings.trial_enabled and not self._claim(email, None, now):
                    raise _Refused
                self._record_signup(
                    org_id,
                    email,
                    full_name,
                    {
                        "terms_version": terms,
                        "accepted_at": accepted_at.isoformat(),
                        "signup_id": str(request_id),
                    },
                )
        except _Refused:
            # The provisioning rolled back; mark the request used so it cannot loop.
            with conn.transaction():
                conn.execute(
                    "UPDATE signup_request SET verified_at = %s, accepted_at = %s "
                    "WHERE id = %s AND verified_at IS NULL AND superseded_at IS NULL",
                    (now, now, request_id),
                )
            raise link_invalid() from None
        _logger.info("signup.verified org_id=%s", org_id)

    async def complete_google(self, browser: str, body: SignupGoogleRequest) -> IdentityId:
        """Create the trial for a person Google vouched for, once the terms are accepted (P2)."""

        company = _name(body.company)
        errors: list[tuple[str, str]] = []
        if company is None:
            errors.append(("company", "Enter your company name."))
        if body.accept_terms is not True:
            errors.append(("accept_terms", "Agree to continue."))
        if errors or company is None:
            raise _invalid(*errors)

        conn = self._connection
        try:
            with conn.transaction():
                # Again under the row lock: a second request for this attempt finds nothing.
                attempt = self.google.verified_trial(browser, lock=True)
                if attempt is None:
                    raise ProblemError(ErrorCode.NOT_FOUND)
                email, subject = attempt.email, attempt.subject
                self._lock_email(email)
                if (
                    conn.execute(
                        "SELECT 1 FROM identity WHERE lower(email) = %s UNION ALL "
                        "SELECT 1 FROM identity_external "
                        "WHERE provider = 'google' AND subject = %s",
                        (email, subject),
                    ).fetchone()
                    is not None
                ):
                    raise _Refused
                if trial_claimed(conn, self._settings, email, subject):
                    raise _Used
                now = self._clock()
                org_id = await self._provision(company, email, subject=subject)
                if not self._claim(email, subject, now):
                    raise _Used
                identity_id = self._record_signup(
                    org_id,
                    email,
                    attempt.full_name,
                    {
                        "terms_version": self._settings.signup_terms_version,
                        "accepted_at": now.isoformat(),
                    },
                )
                self.google.finish_trial(attempt.state_hash)
        except (_Refused, _Used) as refused:
            problem = "trial_already_used" if isinstance(refused, _Used) else "account_exists"
            assert attempt is not None  # both are raised only after the row is locked
            self.google.finish_trial(attempt.state_hash)
            raise ProblemError(
                ErrorCode.CONFLICT,
                detail=_TRIAL_REFUSALS[problem],
                checks={"problem": problem},
            ) from None
        _logger.info("signup.verified org_id=%s", org_id)
        return identity_id

    def _claim(self, email: str, subject: str | None, now: datetime) -> bool:
        """One trial per person: either unique constraint refuses."""

        return (
            self._connection.execute(
                "INSERT INTO trial_claim (id, email_hash, subject_hash, created_at) "
                "VALUES (%s, %s, %s, %s) ON CONFLICT DO NOTHING RETURNING id",
                (uuid4(), *_claim_hashes(self._settings, email, subject), now),
            ).fetchone()
            is not None
        )

    def _record_signup(
        self, org_id: UUID, email: str, full_name: str, accepted: dict[str, object]
    ) -> IdentityId:
        conn = self._connection
        identity = conn.execute("SELECT id FROM identity WHERE email = %s", (email,)).fetchone()
        assert identity is not None
        identity_id = IdentityId(cast(UUID, identity[0]))
        set_initial_display_name(conn, identity_id, full_name)
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, conn), scope):
            audit_event(
                cast(AuditConnection, conn),
                scope,
                actor=AuditActor(ActorKind.SYSTEM),
                action="org.self_serve_signup",
                target_type="organization",
                target_id=org_id,
                after=accepted,
            )
        return identity_id

    async def _provision(
        self,
        company: str,
        email: str,
        *,
        password_hash: str | None = None,
        subject: str | None = None,
    ) -> UUID:
        ends_at = (
            self._clock() + timedelta(days=TRIAL_DAYS) if self._settings.trial_enabled else None
        )
        for _ in range(_CODE_ATTEMPTS):
            try:
                result = await bootstrap(
                    self._connection,
                    org_name=company,
                    org_code=organization_code(company),
                    admin_email=email,
                    password_hash=password_hash,
                    external_subject=subject,
                    trial_ends_at=ends_at,
                    settings=self._settings,
                )
            except OrgCodeTaken:
                continue
            except (BootstrapConflict, IdentityAlreadyExistsError):
                raise _Refused from None
            # Never attach an existing account, and a code this address already belongs to
            # means the address is registered (operator, 12 Dec 2026).
            if not result.created or result.reused_identity:
                raise _Refused
            return result.org_id
        _logger.error("signup.code_exhausted")
        raise ProblemError(ErrorCode.SERVICE_UNAVAILABLE)

    def _lock_email(self, email: str) -> None:
        self._connection.execute(
            "SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))",
            (f"signup:{_key('email', email)}",),
        )

    def _supersede(self, request_id: UUID, now: datetime) -> None:
        """Retire an expired request so a new one can take the address."""

        conn = self._connection
        outbox = SignupOutboxStore(cast(OutboxConnection, conn), request_id)
        outbox.discard_pending_email(VERIFY_TEMPLATE)
        conn.execute(
            "UPDATE signup_request SET superseded_at = %s WHERE id = %s", (now, request_id)
        )

    def _create_pending(self, email: str, full_name: str, company: str, now: datetime) -> None:
        request_id = uuid4()
        self._connection.execute(
            "INSERT INTO signup_request (id, email, full_name, company, terms_version, "
            "created_at, last_sent_at, expires_at) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
            (
                request_id,
                email,
                full_name,
                company,
                self._settings.signup_terms_version,
                now,
                now,
                now + self._ttl,
            ),
        )
        self._send_link(request_id, email, now + self._ttl, now)

    def _add_link(
        self,
        request_id: UUID,
        request_expires: datetime,
        last_sent: datetime,
        email: str,
        now: datetime,
    ) -> None:
        """One more link on a live, locked request, within the interval, life and count bounds."""

        if last_sent > now - timedelta(seconds=self._settings.signup_resend_seconds):
            return
        # The email states whole hours, and a request is never extended.
        if request_expires - now < _MIN_LINK_LIFE:
            return
        conn = self._connection
        (unexpired,) = cast(
            tuple[int],
            conn.execute(
                "SELECT count(*) FROM signup_token WHERE request_id = %s AND expires_at > %s",
                (request_id, now),
            ).fetchone(),
        )
        if unexpired >= _MAX_TOKENS:
            return
        conn.execute("UPDATE signup_request SET last_sent_at = %s WHERE id = %s", (now, request_id))
        self._send_link(request_id, email, min(now + self._ttl, request_expires), now)

    def _send_link(self, request_id: UUID, email: str, expires_at: datetime, now: datetime) -> None:
        token = secrets.token_urlsafe(32)
        self._connection.execute(
            "INSERT INTO signup_token (token_hash, request_id, created_at, expires_at) "
            "VALUES (%s, %s, %s, %s)",
            (hash_session_token(token), request_id, now, expires_at),
        )
        generation = (now - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1)
        SignupOutboxStore(cast(OutboxConnection, self._connection), request_id).add_email(
            to=email,
            template=VERIFY_TEMPLATE,
            subject=subject_for("security.signup_verify"),
            context={
                # token_urlsafe output needs no query encoding
                "verify_url": f"{APP_ORIGIN}/verify?token={token}",
                "expires_hours": int((expires_at - now).total_seconds() // 3600),
            },
            idempotency_key=f"signup-verify:{request_id}:{generation}",
            created_at=now,
            expires_at=expires_at,
        )

    def _notify_existing(self, identity_id: UUID, email: str, now: datetime) -> None:
        """At most one notice per identity per UTC day; the email lock serializes the check."""

        key = f"signup-existing:{identity_id}:{now.date().isoformat()}"
        outbox = IdentityOutboxStore(cast(OutboxConnection, self._connection), identity_id)
        if outbox.has_email(key):
            return
        # A deactivated (or de-identified) account gets no notice; the response is unchanged.
        with contextlib.suppress(IdentityInactive):
            outbox.add_email(
                to=email,
                template=EXISTING_TEMPLATE,
                subject=subject_for("security.signup_existing"),
                context={"sign_in_url": f"{APP_ORIGIN}/sign-in"},
                idempotency_key=key,
                created_at=now,
                expires_at=now + self._ttl,
            )

    def _sweep(self, now: datetime, window: timedelta) -> None:
        # ponytail: the sweep rides signup traffic; move it to the nightly tick if signup
        # volume ever stalls with a backlog.
        old = self._connection.execute(
            "SELECT id FROM signup_request "
            "WHERE (verified_at IS NULL AND superseded_at IS NULL AND expires_at < %s) "
            "OR COALESCE(verified_at, superseded_at) < %s LIMIT 100 FOR UPDATE SKIP LOCKED",
            (now - timedelta(days=7), now - timedelta(days=30)),
        ).fetchall()
        for (request_id,) in old:
            # Its mail goes with it, so the messages that were sent stay as a number: the monthly
            # total is the provider's quota (E30-S13 P12). The setting shows this request's rows.
            self._connection.execute(
                "SELECT set_config('app.signup_id', %s, true)", (str(request_id),)
            )
            self._connection.execute(
                "INSERT INTO email_sent_removed (month, sent) "
                "SELECT date_trunc('month', sent_at AT TIME ZONE 'UTC')::date, count(*) "
                "FROM outbox WHERE signup_id = %s AND topic = 'email' AND sent_at IS NOT NULL "
                "GROUP BY 1 ON CONFLICT (month) "
                "DO UPDATE SET sent = email_sent_removed.sent + EXCLUDED.sent",
                (request_id,),
            )
            self._connection.execute("DELETE FROM signup_request WHERE id = %s", (request_id,))
        self._connection.execute(
            "DELETE FROM signup_rate_limit WHERE id IN (SELECT id FROM signup_rate_limit "
            "WHERE occurred_at <= %s LIMIT 100 FOR UPDATE SKIP LOCKED)",
            (now - window,),
        )
