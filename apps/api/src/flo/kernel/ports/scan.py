"""Synchronous basic-check scanning port; full reputation scanning follows at graduation."""

from dataclasses import dataclass
from typing import Literal, Protocol

ScanVerdict = Literal["basic_checks_passed", "rejected"]
# Only the SHA-256 leaves the system, never the file or its name. "unavailable" covers a timeout,
# an error, a rate limit and an unreadable answer: absence of an answer is never "unknown".
ReputationAnswer = Literal["known_malware", "unknown", "unavailable"]


@dataclass(frozen=True)
class ScanResult:
    verdict: ScanVerdict
    media_type: str | None
    reason: str | None


class Scanner(Protocol):
    def scan(self, data: bytes, *, filename: str) -> ScanResult: ...


class HashReputation(Protocol):
    def lookup(self, sha256: str) -> ReputationAnswer: ...
