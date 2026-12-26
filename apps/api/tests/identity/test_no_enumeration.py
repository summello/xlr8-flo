from __future__ import annotations

import json
import logging
import statistics
import time
from dataclasses import asdict
from unittest.mock import patch
from uuid import uuid4

import pytest
from argon2 import PasswordHasher

from flo.kernel.identity import PasswordPolicyError, build_local_identity_provider
from flo.kernel.identity.port import IdentityId, IdentityProvider

from .conftest import FakeIdentityConnection, fast_settings, run


def _failure_wire_bytes(result: object) -> bytes:
    return json.dumps(asdict(result), sort_keys=True, separators=(",", ":")).encode()


def test_unknown_email_and_wrong_password_have_byte_identical_failure_results(
    identity_provider: IdentityProvider,
    identity_connection: FakeIdentityConnection,
) -> None:
    run(identity_provider.create_identity("known@example.test", "the known safe passphrase"))

    wrong_email = run(
        identity_provider.authenticate("unknown@example.test", "an incorrect safe passphrase")
    )
    wrong_password = run(
        identity_provider.authenticate("known@example.test", "an incorrect safe passphrase")
    )

    assert wrong_email == wrong_password
    assert wrong_email.status == wrong_password.status
    assert _failure_wire_bytes(wrong_email) == _failure_wire_bytes(wrong_password)

    identity_id, _ = identity_connection.identities["known@example.test"]
    identity_connection.identities["known@example.test"] = (identity_id, "invalid hash")
    malformed_hash = run(
        identity_provider.authenticate("known@example.test", "an incorrect safe passphrase")
    )
    assert malformed_hash == wrong_email


def test_a_new_provider_does_the_same_hashing_for_a_known_and_an_unknown_account(
    identity_connection: FakeIdentityConnection,
) -> None:
    """Each request builds its own provider, so its first answer is the one that is timed."""

    async def work(email: str | None) -> list[str]:
        provider = await build_local_identity_provider(identity_connection, fast_settings())
        done: list[str] = []
        hash_, verify = PasswordHasher.hash, PasswordHasher.verify

        def hashing(self: PasswordHasher, password: str) -> str:
            done.append("hash")
            return hash_(self, password)

        def verifying(self: PasswordHasher, stored: str, password: str) -> bool:
            done.append("verify")
            return verify(self, stored, password)

        with (
            patch.object(PasswordHasher, "hash", hashing),
            patch.object(PasswordHasher, "verify", verifying),
        ):
            if email is None:
                await provider.verify_current_password(known, "an incorrect safe passphrase")
            elif email == "unknown id":
                await provider.verify_current_password(
                    IdentityId(uuid4()), "an incorrect safe passphrase"
                )
            else:
                await provider.authenticate(email, "an incorrect safe passphrase")
        return done

    provider = run(build_local_identity_provider(identity_connection, fast_settings()))
    known = run(provider.create_identity("known@example.test", "the known safe passphrase"))
    for who in ("known@example.test", "unknown@example.test", None, "unknown id"):
        assert run(work(who)) == ["hash", "verify"], who


def test_unknown_email_and_wrong_password_medians_differ_by_less_than_ten_percent(
    identity_provider: IdentityProvider,
) -> None:
    run(identity_provider.create_identity("known@example.test", "the known safe passphrase"))
    unknown_timings: list[int] = []
    wrong_timings: list[int] = []

    for _ in range(100):
        started = time.perf_counter_ns()
        run(identity_provider.authenticate("unknown@example.test", "an incorrect safe passphrase"))
        unknown_timings.append(time.perf_counter_ns() - started)

        started = time.perf_counter_ns()
        run(identity_provider.authenticate("known@example.test", "an incorrect safe passphrase"))
        wrong_timings.append(time.perf_counter_ns() - started)

    unknown_median = statistics.median(unknown_timings)
    wrong_median = statistics.median(wrong_timings)
    relative_difference = abs(unknown_median - wrong_median) / max(unknown_median, wrong_median)

    assert relative_difference < 0.10


@pytest.mark.parametrize(
    ("path", "expected_authenticated"),
    [
        ("unknown", False),
        ("current_mismatch", False),
        ("stale_mismatch", False),
        ("malformed", False),
        ("current_success", True),
        ("stale_success", True),
    ],
)
def test_each_authentication_path_performs_exactly_one_verification(
    identity_connection: FakeIdentityConnection,
    path: str,
    expected_authenticated: bool,
) -> None:
    password = "the known safe passphrase"
    if path.startswith("stale"):
        old_provider = run(
            build_local_identity_provider(identity_connection, fast_settings(time_cost=1))
        )
        run(old_provider.create_identity("known@example.test", password))
    elif path != "unknown":
        current_provider = run(
            build_local_identity_provider(identity_connection, fast_settings(time_cost=2))
        )
        run(current_provider.create_identity("known@example.test", password))

    provider = run(build_local_identity_provider(identity_connection, fast_settings(time_cost=2)))
    if path == "malformed":
        identity_id, _ = identity_connection.identities["known@example.test"]
        identity_connection.identities["known@example.test"] = (identity_id, "invalid hash")

    email = "unknown@example.test" if path == "unknown" else "known@example.test"
    attempted_password = password if path.endswith("success") else "an incorrect safe passphrase"
    original_verify = PasswordHasher.verify

    with patch.object(
        PasswordHasher,
        "verify",
        autospec=True,
        side_effect=original_verify,
    ) as verify:
        result = run(provider.authenticate(email, attempted_password))

    assert result.authenticated is expected_authenticated
    assert verify.call_count == 1


def test_passwords_do_not_appear_in_results_errors_logs_or_stored_rows(
    identity_provider: IdentityProvider,
    identity_connection: FakeIdentityConnection,
    caplog: pytest.LogCaptureFixture,
) -> None:
    sensitive = "never expose this safe passphrase"
    caplog.set_level(logging.DEBUG)
    run(identity_provider.create_identity("secret@example.test", sensitive))
    failure = run(identity_provider.authenticate("secret@example.test", sensitive + " wrong"))

    with pytest.raises(PasswordPolicyError) as captured:
        run(identity_provider.create_identity("invalid@example.test", "too short"))

    observable = " ".join(
        [
            repr(failure),
            repr(captured.value),
            str(captured.value),
            caplog.text,
            *[repr(row) for row in identity_connection.identities.values()],
        ]
    )
    assert sensitive not in observable
    assert "too short" not in observable
