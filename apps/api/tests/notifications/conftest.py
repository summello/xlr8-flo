"""Two tenants, real sessions, and helpers to add members who can log in."""

from contextlib import contextmanager
from uuid import uuid4

from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import tenant_transaction
from tests.requisitions.test_header import bootstrap_db as bootstrap_db
from tests.requisitions.test_header import empty_database as empty_database
from tests.requisitions.test_header import header_db as header_db


def member(db, email, org=None):
    """A member of `org` (default: the first tenant) who shares the admin's password."""
    conn, org = db[0], org or db[1]
    user = uuid4()
    conn.execute(
        "INSERT INTO identity(id,email,password_hash) "
        "SELECT %s,%s,password_hash FROM identity WHERE email='admin@example.test'",
        (user, email),
    )
    conn.execute("INSERT INTO identity_membership(identity_id,org_id) VALUES(%s,%s)", (user, org))
    conn.execute(
        "INSERT INTO user_role(id,org_id,user_id,role_id,scope_type,scope_id) "
        "SELECT gen_random_uuid(),%s,%s,id,'org',%s FROM role WHERE org_id=%s LIMIT 1",
        (org, user, org, org),
    )
    return user


@contextmanager
def tx(db, org=None):
    scope = Scope(org or db[1])
    with correlation_context("notification-tests"), tenant_transaction(db[0], scope):
        yield scope


def rows(db, sql, params=()):
    with tx(db):
        return db[0].execute(sql, params).fetchall()
