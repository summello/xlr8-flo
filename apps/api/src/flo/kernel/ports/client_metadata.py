"""What an AI assistant says about itself at the address that is its `client_id` (E30-S14 P3)."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol


class ClientMetadataError(Exception):
    """The address or the document behind it cannot be trusted."""


@dataclass(frozen=True, slots=True)
class ClientDocument:
    client_name: str
    redirect_uris: tuple[str, ...]


class ClientMetadata(Protocol):
    def fetch(self, client_id: str) -> ClientDocument:
        """Blocking. Raises ClientMetadataError."""
        ...
