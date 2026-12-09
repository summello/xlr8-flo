"""Governed shared dashboard views (E15-S16, D-57..D-59, D-63): published, then retired for good."""

from collections.abc import Mapping
from typing import cast
from uuid import UUID, uuid4

import psycopg

from flo.kernel.audit import ActorKind, AuditActor, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import GrantedScopes
from flo.kernel.db.repo import ScopedRepo
from flo.kernel.errors import ErrorCode, ProblemError
from flo.kernel.identity import IdentityId
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.customfields.service import matching_roots
from flo.modules.reporting.schemas import SharedViewRead, SharedViewWrite
from flo.modules.vendors.schemas import conflict, expected_version, stale

FIELDS = (
    "name",
    "unit_id",
    "project_id",
    "grain",
    "period",
    "from_date",
    "to_date",
    "tag_ids",
    "no_value_ids",
)
_COLUMNS = ("id", *FIELDS, "status", "version")
_SELECT = f"SELECT {', '.join(_COLUMNS)} FROM shared_view WHERE org_id = %(org_id)s"  # noqa: S608
# D-58: the one visibility rule, for the list and for the locked read behind edit and retire.
# An organisation view (both ids NULL) matches only an organisation-level report.view grant.
_VISIBLE = (
    "(%(view_all)s OR unit_id = ANY(%(view_units)s::uuid[])"
    " OR project_id = ANY(%(view_projects)s::uuid[]))"
)


def _view_params(granted: GrantedScopes) -> dict[str, object]:
    return {
        "view_all": granted.org_wide,
        "view_units": sorted(granted.bu_ids),
        "view_projects": sorted(granted.project_ids),
    }


class SharedViewRepository(ScopedRepo[object]):
    def __init__(self, connection: psycopg.Connection[tuple[object, ...]], scope: Scope) -> None:
        super().__init__(connection, scope)
        self.connection = connection

    def rows(self, tail: str, params: Mapping[str, object]) -> list[SharedViewRead]:
        cursor = self.connection.execute(f"{_SELECT} {tail}", self.scoped_params(params))
        return [
            SharedViewRead.model_validate(dict(zip(_COLUMNS, row, strict=True)))
            for row in cursor.fetchall()
        ]

    def write(self, sql: str, params: Mapping[str, object]) -> None:
        self.connection.execute(sql, self.scoped_params(params))


class SharedViewService:
    def __init__(
        self,
        connection: psycopg.Connection[tuple[object, ...]],
        scope: Scope,
        actor_id: IdentityId,
    ) -> None:
        self.connection = connection
        self.scope = scope
        self.actor_id = actor_id
        self.repo = SharedViewRepository(connection, scope)

    def list(self, granted: GrantedScopes) -> list[SharedViewRead]:
        # ponytail: unpaged; page when an organisation passes ~500 published views
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            return self.repo.rows(
                f"AND status = 'published' AND {_VISIBLE} ORDER BY lower(name), id",
                _view_params(granted),
            )

    def publish(self, body: SharedViewWrite, granted: GrantedScopes) -> SharedViewRead:
        self._check_filter(body, granted)
        id = uuid4()
        values = body.model_dump()
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            self.repo.write(
                f"INSERT INTO shared_view (id, org_id, created_by, {', '.join(FIELDS)}) "  # noqa: S608
                "VALUES (%(id)s, %(org_id)s, %(actor)s, "
                f"{', '.join(f'%({name})s' for name in FIELDS)})",
                {**values, "id": id, "actor": self.actor_id},
            )
            self._audit("shared_view.publish", id, None, {**values, "status": "published"})
            return self._read(id)

    def update(
        self, id: UUID, body: SharedViewWrite, if_match: str | None, granted: GrantedScopes
    ) -> SharedViewRead:
        expected = expected_version(if_match, "shared view")
        self._check_filter(body, granted)
        values = body.model_dump()
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            before = self._locked(id, granted)
            if before.status == "retired":
                raise conflict(
                    "retired", "This shared view is retired and can no longer be changed."
                )
            if before.version != expected:
                raise stale("shared view")
            self.repo.write(
                f"UPDATE shared_view SET {', '.join(f'{n} = %({n})s' for n in FIELDS)}, "  # noqa: S608
                "version = version + 1 WHERE org_id = %(org_id)s AND id = %(id)s",
                {**values, "id": id},
            )
            old = before.model_dump()
            changed = [name for name in FIELDS if values[name] != old[name]]
            self._audit(
                "shared_view.update",
                id,
                {name: old[name] for name in changed},
                {name: values[name] for name in changed},
            )
            return self._read(id)

    def retire(self, id: UUID, if_match: str | None, granted: GrantedScopes) -> SharedViewRead:
        expected = expected_version(if_match, "shared view")
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            before = self._locked(id, granted)
            if before.status == "retired":
                raise conflict("already_retired", "This shared view is already retired.")
            if before.version != expected:
                raise stale("shared view")
            self.repo.write(
                "UPDATE shared_view SET status = 'retired', retired_at = now(), "
                "retired_by = %(actor)s, version = version + 1 "
                "WHERE org_id = %(org_id)s AND id = %(id)s",
                {"id": id, "actor": self.actor_id},
            )
            self._audit(
                "shared_view.retire",
                id,
                {"status": "published", "version": before.version},
                {"status": "retired", "version": before.version + 1},
            )
            return self._read(id)

    def _check_filter(self, body: SharedViewWrite, granted: GrantedScopes) -> None:
        # The check every filtered report read makes (E16-S10 P4/P6); its answer is not needed.
        if body.tag_ids or body.no_value_ids:
            matching_roots(self.connection, self.scope, granted, body.tag_ids, body.no_value_ids)

    def _locked(self, id: UUID, granted: GrantedScopes) -> SharedViewRead:
        # D-63: a view the caller cannot read does not exist for them.
        rows = self.repo.rows(
            f"AND id = %(id)s AND {_VISIBLE} FOR UPDATE", {"id": id, **_view_params(granted)}
        )
        if not rows:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return rows[0]

    def _read(self, id: UUID) -> SharedViewRead:
        return self.repo.rows("AND id = %(id)s", {"id": id})[0]

    def _audit(self, action: str, id: UUID, before: object | None, after: object) -> None:
        audit_event(
            cast(AuditConnection, self.connection),
            self.scope,
            actor=AuditActor(ActorKind.USER, self.actor_id),
            action=action,
            target_type="shared_view",
            target_id=id,
            before=before,
            after=after,
        )
