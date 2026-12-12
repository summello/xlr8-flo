"""Stable API errors and RFC 9457 problem-detail responses."""

from flo.kernel.errors.codes import (
    ERROR_TAXONOMY,
    ErrorCode,
    ProblemError,
    conflict,
    expected_version,
    stale,
)
from flo.kernel.errors.handler import install_problem_details
from flo.kernel.errors.schema import ProblemDetails, ProblemFieldError

__all__ = [
    "ERROR_TAXONOMY",
    "ErrorCode",
    "ProblemDetails",
    "ProblemError",
    "ProblemFieldError",
    "conflict",
    "expected_version",
    "install_problem_details",
    "stale",
]
