"""Migration up/down/up and the backfill from live sessions (E18-S03 P4, P5)."""

from uuid import uuid4

import psycopg

from flo.kernel.migrate import discover_migrations
from tests.kernel.test_migrate import MIGRATIONS
from tests.kernel.test_migrate import empty_database as empty_database


def test_mau_day_migration_backfills_only_countable_sessions_and_reverses(empty_database):
    revisions = discover_migrations(MIGRATIONS)
    mau = next(r for r in revisions if r.path.name.endswith("_mau_day.py"))
    with psycopg.connect(empty_database, autocommit=True) as conn:
        for revision in revisions:
            if revision is mau:
                break
            revision.upgrade(conn)
        org, identity = uuid4(), uuid4()
        conn.execute("SET session_replication_role = replica")
        conn.execute(
            "INSERT INTO identity (id, email, password_hash) "
            "VALUES (%s, %s, '$argon2id$test-placeholder')",
            (identity, "mau@example.test"),
        )
        for index, (org_id, mfa, age) in enumerate(
            ((org, True, 3), (uuid4(), False, 3), (None, True, 3), (uuid4(), True, 40))
        ):
            conn.execute(
                """INSERT INTO auth_session (id, identity_id, token_hash, created_at,
                   last_seen_at, last_auth_at, mfa_verified_at, idle_timeout_seconds,
                   idle_expires_at, absolute_expires_at, ip_prefix, user_agent, org_id)
                   SELECT %s, %s, %s, t, t, t, CASE WHEN %s THEN t END, 60,
                          t + interval '1 hour', t + interval '2 hour', NULL, 'test', %s
                     FROM (SELECT now() - make_interval(days => %s) AS t) s""",
                (uuid4(), identity, str(index) * 64, mfa, org_id, age),
            )
        # stays in replica mode: the seeded sessions name organizations that have no row

        for _ in range(2):  # down then up again: the sessions survive and refill it
            mau.upgrade(conn)
            assert conn.execute(
                "SELECT org_id, identity_id, day = ((now() - interval '3 days') "
                "AT TIME ZONE 'UTC')::date FROM mau_day"
            ).fetchall() == [(org, identity, True)]
            mau.downgrade(conn)
            assert conn.execute("SELECT to_regclass('mau_day')").fetchone() == (None,)
            assert conn.execute("SELECT count(*) FROM auth_session").fetchone() == (4,)
