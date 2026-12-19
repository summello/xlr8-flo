"""Closed error-code taxonomy for user-visible API failures."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from flo.kernel.errors.schema import ProblemFieldError


class ErrorCode(StrEnum):
    """Stable machine-readable codes; additions require a taxonomy entry."""

    BAD_REQUEST = "bad-request"
    CONFLICT = "conflict"
    FORBIDDEN = "forbidden"
    IDEMPOTENCY_KEY_REUSED = "idempotency_key_reused"
    INVALID_OR_EXPIRED = "invalid_or_expired"
    INSUFFICIENT_BUDGET = "insufficient-budget"
    INTERNAL_ERROR = "internal-error"
    METHOD_NOT_ALLOWED = "method-not-allowed"
    MFA_ENROLLMENT_REQUIRED = "mfa-enrollment-required"
    MFA_VERIFICATION_REQUIRED = "mfa-verification-required"
    PAYLOAD_TOO_LARGE = "payload-too-large"
    ORGANIZATION_SELECTION_REQUIRED = "organization-selection-required"
    NOT_FOUND = "not-found"
    REQUEST_IN_FLIGHT = "request_in_flight"
    SERVICE_UNAVAILABLE = "service-unavailable"
    STEP_UP_REQUIRED = "step-up-required"
    TOO_MANY_REQUESTS = "too-many-requests"
    UNAUTHORIZED = "unauthorized"
    UNSUPPORTED_MEDIA_TYPE = "unsupported-media-type"
    VALIDATION_FAILED = "validation-failed"


@dataclass(frozen=True, slots=True)
class ErrorTaxonomyEntry:
    """The immutable public contract for one error code."""

    status: int
    type_uri: str
    title: str
    detail: str
    recovery: str | None = None


ERROR_TAXONOMY: dict[ErrorCode, ErrorTaxonomyEntry] = {
    ErrorCode.BAD_REQUEST: ErrorTaxonomyEntry(
        status=400,
        type_uri="https://xlr8flo.app/errors/bad-request",
        title="The request could not be processed",
        detail="The request was not processed. No data was changed.",
        recovery="Check the request and try again.",
    ),
    ErrorCode.CONFLICT: ErrorTaxonomyEntry(
        status=409,
        type_uri="https://xlr8flo.app/errors/conflict",
        title="The request conflicts with the current record",
        detail="The record changed or is not in the required state. No data was changed.",
        recovery="Refresh the record, review its current state, and try again.",
    ),
    ErrorCode.FORBIDDEN: ErrorTaxonomyEntry(
        status=403,
        type_uri="https://xlr8flo.app/errors/forbidden",
        title="You cannot perform this action",
        detail="Your account does not have permission for this action. No data was changed.",
        recovery="Ask an organization administrator for access or choose another action.",
    ),
    ErrorCode.IDEMPOTENCY_KEY_REUSED: ErrorTaxonomyEntry(
        status=422,
        type_uri="https://xlr8flo.app/errors/idempotency_key_reused",
        title="This idempotency key was already used",
        detail="The key belongs to a different request. No data was changed.",
        recovery="Use a new Idempotency-Key for a different request.",
    ),
    ErrorCode.INSUFFICIENT_BUDGET: ErrorTaxonomyEntry(
        status=409,
        type_uri="https://xlr8flo.app/errors/insufficient-budget",
        title="Insufficient available budget",
        detail="The request exceeds the available budget. No funds were reserved.",
        recovery=(
            "Reduce the requested amount, transfer funds into the project, or request an override."
        ),
    ),
    ErrorCode.INVALID_OR_EXPIRED: ErrorTaxonomyEntry(
        status=400,
        type_uri="https://xlr8flo.app/errors/invalid_or_expired",
        title="This reset link is invalid or expired",
        detail="The reset link is invalid, expired, or has already been used. No data was changed.",
        recovery="Request a new password reset link and try again.",
    ),
    ErrorCode.INTERNAL_ERROR: ErrorTaxonomyEntry(
        status=500,
        type_uri="https://xlr8flo.app/errors/internal-error",
        title="The request could not be completed",
        detail="An unexpected error prevented the request from completing.",
    ),
    ErrorCode.METHOD_NOT_ALLOWED: ErrorTaxonomyEntry(
        status=405,
        type_uri="https://xlr8flo.app/errors/method-not-allowed",
        title="This action is not available",
        detail="The requested action is not available for this resource. No data was changed.",
        recovery="Use one of the actions supported by this resource.",
    ),
    ErrorCode.MFA_ENROLLMENT_REQUIRED: ErrorTaxonomyEntry(
        status=403,
        type_uri="https://xlr8flo.app/errors/mfa-enrollment-required",
        title="Set up multi-factor authentication to continue",
        detail="This privileged identity must enroll a current MFA factor before continuing.",
        recovery="Complete MFA enrollment or sign out.",
    ),
    ErrorCode.MFA_VERIFICATION_REQUIRED: ErrorTaxonomyEntry(
        status=403,
        type_uri="https://xlr8flo.app/errors/mfa-verification-required",
        title="Verify multi-factor authentication to continue",
        detail="This session must verify its enrolled MFA factor before continuing.",
        recovery="Enter a current authenticator or recovery code, then try again.",
    ),
    ErrorCode.ORGANIZATION_SELECTION_REQUIRED: ErrorTaxonomyEntry(
        status=403,
        type_uri="https://xlr8flo.app/errors/organization-selection-required",
        title="Choose an organization to continue",
        detail="This session must choose an organization before continuing.",
        recovery="Choose which organization to work in, or sign out.",
    ),
    ErrorCode.NOT_FOUND: ErrorTaxonomyEntry(
        status=404,
        type_uri="https://xlr8flo.app/errors/not-found",
        title="Record not found",
        detail="The requested record was not found. No data was changed.",
        recovery="Check the address or return to the previous page and choose the record again.",
    ),
    ErrorCode.PAYLOAD_TOO_LARGE: ErrorTaxonomyEntry(
        status=413,
        type_uri="https://xlr8flo.app/errors/payload-too-large",
        title="The upload is too large",
        detail="The upload exceeds the 10 MiB limit. No import batch was created.",
        recovery="Choose a smaller file and upload again.",
    ),
    ErrorCode.REQUEST_IN_FLIGHT: ErrorTaxonomyEntry(
        status=409,
        type_uri="https://xlr8flo.app/errors/request_in_flight",
        title="This request is already in progress",
        detail="Another request with this Idempotency-Key is still running.",
        recovery="Wait one second, then retry with the same Idempotency-Key.",
    ),
    ErrorCode.SERVICE_UNAVAILABLE: ErrorTaxonomyEntry(
        status=503,
        type_uri="https://xlr8flo.app/errors/service-unavailable",
        title="The service is temporarily unavailable",
        detail="The request could not be completed. No data was changed.",
        recovery="Try again in a few minutes. If the problem continues, contact support.",
    ),
    ErrorCode.STEP_UP_REQUIRED: ErrorTaxonomyEntry(
        status=403,
        type_uri="https://xlr8flo.app/errors/step-up-required",
        title="Confirm your identity to continue",
        detail="This action requires authentication completed within the last 15 minutes.",
        recovery="Verify your current MFA factor, then retry the original action.",
    ),
    ErrorCode.TOO_MANY_REQUESTS: ErrorTaxonomyEntry(
        status=429,
        type_uri="https://xlr8flo.app/errors/too-many-requests",
        title="Too many requests were sent",
        detail="The request limit was reached. No data was changed.",
        recovery="Wait before trying again.",
    ),
    ErrorCode.UNAUTHORIZED: ErrorTaxonomyEntry(
        status=401,
        type_uri="https://xlr8flo.app/errors/unauthorized",
        title="Sign-in is required",
        detail="A current sign-in is required for this request. No data was changed.",
        recovery="Sign in and try again.",
    ),
    ErrorCode.UNSUPPORTED_MEDIA_TYPE: ErrorTaxonomyEntry(
        status=415,
        type_uri="https://xlr8flo.app/errors/unsupported-media-type",
        title="The request format is not supported",
        detail="The request body format is not supported. No data was changed.",
        recovery="Use a supported Content-Type and send the request again.",
    ),
    ErrorCode.VALIDATION_FAILED: ErrorTaxonomyEntry(
        status=422,
        type_uri="https://xlr8flo.app/errors/validation-failed",
        title="Some values need attention",
        detail="The request contains invalid values. Your submitted values were preserved.",
        recovery="Correct the listed values and submit the request again.",
    ),
}


class ProblemError(Exception):
    """A safe, deliberate API error backed by exactly one taxonomy code."""

    def __init__(
        self,
        code: ErrorCode,
        *,
        detail: str | None = None,
        errors: tuple[ProblemFieldError, ...] = (),
        checks: Mapping[str, str] | None = None,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(code.value)
        self.code = code
        self.detail = detail
        self.errors = errors
        self.checks = dict(checks) if checks is not None else None
        self.headers = dict(headers) if headers is not None else None


def conflict(label: str, detail: str) -> ProblemError:
    """A 409 whose stable `problem` label the client can switch on."""
    return ProblemError(ErrorCode.CONFLICT, detail=detail, checks={"problem": label})


def expected_version(header: str | None, thing: str) -> int:
    """Parse If-Match (m2-conventions O): missing or non-integer is 400."""
    if header is None:
        raise ProblemError(
            ErrorCode.BAD_REQUEST,
            detail=f"Supply If-Match with the {thing} version.",
            checks={"problem": "if_match_required"},
        )
    try:
        return int(header.strip().strip('"'))
    except ValueError:
        raise ProblemError(
            ErrorCode.BAD_REQUEST, detail="If-Match must contain an integer version."
        ) from None


def stale(thing: str) -> ProblemError:
    return conflict("stale_version", f"The {thing} changed. Reload it and retry your update.")
