"""Per-tenant feature flags (SUP-004): the read, and the operator command that sets one.

    python -m flo.modules.org.features set --org-code X --feature assets on|off|default

A flag hides a module's screens and routes; it never changes stored data or money flows.
"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from typing import cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.features import FEATURES
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction

type Connection = psycopg.Connection[tuple[object, ...]]


def disabled_features(connection: Connection, org_id: UUID) -> list[str]:
    """Registered features that are off for this organization; unknown stored keys are ignored."""
    row = connection.execute(
        "SELECT feature_overrides FROM organization_code WHERE org_id = %s", (org_id,)
    ).fetchone()
    overrides = {} if row is None else cast(dict[str, object], row[0])
    return [key for key, default in FEATURES.items() if not overrides.get(key, default)]


def set_feature(connection: Connection, org_code: str, feature: str, enabled: bool | None) -> bool:
    """Override (or with None reset) one tenant's flag and audit it. False: unknown code."""
    with connection.transaction(), correlation_context(str(uuid4())):
        row = connection.execute(
            "SELECT org_id FROM organization_code WHERE code = %s FOR UPDATE", (org_code.upper(),)
        ).fetchone()
        if row is None:
            return False
        org_id = cast(UUID, row[0])
        scope = Scope(org_id)
        with tenant_transaction(cast(RlsSession, connection), scope):
            before = feature not in disabled_features(connection, org_id)
            if enabled is None:
                connection.execute(
                    "UPDATE organization_code SET feature_overrides = feature_overrides - %s::text "
                    "WHERE org_id = %s",
                    (feature, org_id),
                )
            else:
                connection.execute(
                    "UPDATE organization_code SET feature_overrides = feature_overrides "
                    "|| jsonb_build_object(%s::text, %s::boolean) WHERE org_id = %s",
                    (feature, enabled, org_id),
                )
            audit_event(
                cast(AuditConnection, connection),
                scope,
                actor=AuditActor(ActorKind.SYSTEM),
                action="org.feature_changed",
                target_type="organization",
                target_id=org_id,
                before={"feature": feature, "enabled": before},
                after={
                    "feature": feature,
                    "enabled": feature not in disabled_features(connection, org_id),
                },
            )
    return True


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    command = commands.add_parser("set")
    command.add_argument("--org-code", required=True)
    command.add_argument("--feature", required=True, choices=sorted(FEATURES))
    command.add_argument("state", choices=("on", "off", "default"))
    args = parser.parse_args(argv)  # exits 2 on an unknown feature or state
    url = Settings().database_url
    if url is None:
        print("Configure DATABASE_URL before changing a feature.", file=sys.stderr)
        return 2
    enabled = None if args.state == "default" else args.state == "on"
    with psycopg.connect(url.get_secret_value(), autocommit=True) as connection:
        if not set_feature(connection, args.org_code, args.feature, enabled):
            print("Unknown organization code.", file=sys.stderr)
            return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
