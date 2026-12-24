"""E19-S02: enrolment material must never reach idempotency_key (ASVS 11.3.3, 14.2.4)."""

import asyncio

from tests.isolation.test_real_sessions import build_app, client, login
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import create


def test_mfa_enrolment_secret_and_recovery_codes_are_never_stored(bootstrap_db):
    create(bootstrap_db)
    app = build_app(bootstrap_db)

    async def scenario():
        async with client(app) as browser:
            await login(browser)  # enrols with an Idempotency-Key, as the web client does

    asyncio.run(scenario())
    with bootstrap_db.transaction():
        stored = bootstrap_db.execute(
            "SELECT endpoint FROM idempotency_key WHERE endpoint = '/api/v1/auth/mfa/enroll'"
            " OR response_body::text LIKE '%recovery_codes%'"
        ).fetchall()
    assert stored == []
