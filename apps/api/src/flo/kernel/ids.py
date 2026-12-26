"""Identifier types shared across kernel packages; imports nothing from ``flo``."""

from typing import NewType
from uuid import UUID

IdentityId = NewType("IdentityId", UUID)
