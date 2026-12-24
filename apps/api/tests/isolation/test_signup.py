"""TEN-010: the pre-tenant signup routes select no tenant and grant nothing."""

from __future__ import annotations

from uuid import uuid4

import pytest
from pydantic import ValidationError

from flo.kernel.idempotency.middleware import IDEMPOTENCY_BYPASS_PATHS
from flo.modules.org.schemas import SignupRequest, SignupResendRequest, SignupVerifyRequest
from tests.kernel.test_migrate import empty_database as empty_database
from tests.org.signup_support import CSRF_HEADER_NAME, count, form, outbox, post, token_of, verify
from tests.org.signup_support import signup_db as signup_db
from tests.org.test_bootstrap import bootstrap_db as bootstrap_db
from tests.org.test_bootstrap import create

POSTS = ("/api/v1/signup", "/api/v1/signup/resend", "/api/v1/signup/verify")


def test_signup_routes_select_no_tenant_and_grant_no_session(signup_db):
    conn = signup_db
    other = create(conn, "OTHER", "other@example.test")
    for model in (SignupRequest, SignupResendRequest, SignupVerifyRequest):
        with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
            model.model_validate({"org_id": str(other.org_id)})
    for path in POSTS:
        response = post(path, {"org_id": str(other.org_id)})
        assert response.status_code == 422, path
    assert count(conn, "signup_request") == 0
    assert post("/api/v1/signup", form()).status_code == 202
    verified = verify(token_of(outbox(conn)[0]))
    assert verified.status_code == 200
    assert "flo_session" not in verified.headers.get("set-cookie", "")
    assert count(conn, "auth_session") == 0
    assert count(conn, "identity_membership") == 2  # the newcomer joined no existing tenant


def test_signup_posts_are_never_replayed(signup_db):
    assert set(POSTS) <= IDEMPOTENCY_BYPASS_PATHS
    key = {"Idempotency-Key": str(uuid4())}
    for _ in range(2):
        assert post("/api/v1/signup", form(), headers=key).status_code == 202
    assert count(signup_db, "idempotency_key") == 0
    assert count(signup_db, "signup_rate_limit") > 3  # both ran
    assert count(signup_db, "signup_request") == 1  # and the second replaced nothing


def test_signup_posts_without_the_csrf_token_are_refused(signup_db):
    for path in POSTS:
        response = post(path, form(), headers={CSRF_HEADER_NAME: "wrong"})
        assert response.status_code == 403, path
    assert count(signup_db, "signup_rate_limit") == 0
