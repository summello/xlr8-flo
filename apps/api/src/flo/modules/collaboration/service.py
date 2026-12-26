"""Authorized, tenant-scoped notes and retained private attachment versions."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, fields, replace
from typing import Any, NoReturn, cast
from uuid import UUID, uuid4

import psycopg
from starlette.requests import Request

from flo.kernel.audit import ActorKind, AuditActor, Outcome, audit_event
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.authz import AuthorizationTarget, permits
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.identity import IdentityId
from flo.kernel.jobs.queue import JobConnection, JobQueue
from flo.kernel.multipart import MultipartUpload
from flo.kernel.ports.scan import HashReputation, ReputationAnswer, Scanner
from flo.kernel.ports.storage import Storage, opaque_storage_key
from flo.kernel.storage import put_pending, settle_pending
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.collaboration.models import CollaborationRepository
from flo.modules.collaboration.scan_rules import BasicChecksScanner, safe_name
from flo.modules.collaboration.schemas import (
    AttachmentRead,
    NoteCreate,
    NotePatch,
    NoteRead,
    NoteRevisionRead,
    SubscriptionRead,
)
from flo.modules.customfields.service import (
    DocumentTagOptions,
    DocumentTagRead,
    DocumentTagsWrite,
    document_tag_options,
    lock_tags,
    read_tags,
    set_tags,
)
from flo.modules.identity.service import (
    AuthorizationConnection,
    AuthorizationResolver,
    IdentityAuthorizationConnection,
    active_user_ids,
    organization_is_demo,
)
from flo.modules.identity.service import (
    AuthorizationTarget as OrgTarget,
)
from flo.modules.notifications.service import notify
from flo.modules.ops.service import uploads_paused
from flo.modules.org.service import assert_within

__all__ = [
    "CollaborationService",
    "DocumentAccess",
    "external_notes_for",
    "register_document_access",
    "lock_note",
]


@dataclass(frozen=True)
class DocumentAccess:
    document_type: str
    read_permission: str
    write_permission: str
    target: Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID], AuthorizationTarget]
    # Raises when the document no longer accepts attachment changes (an RFQ past draft).
    write_guard: Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID], None] | None = None
    # Replaces the write_permission check when the document decides who may write per record
    # (a vendor requester on their own draft); it raises to refuse.
    write_authorize: (
        Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID, UUID | None], None] | None
    ) = None
    # Runs after the read permission passes and raises when the document is sealed to this actor
    # (a bid's evidence before its deadline); it never runs for writes.
    read_guard: (
        Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID, UUID | None], None] | None
    ) = None
    # Runs, after the read check, when a note is created `shareable` or edited to a `shareable`
    # result; it raises to refuse. None (every type but purchase_order) keeps the read rule.
    share_authorize: (
        Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID, UUID | None], None] | None
    ) = None
    # E17-S05. The record page as a LINK_TARGETS path template with "{id}"; None: notices link "/".
    page: str | None = None
    # E17-S05. The document number a notice shows (D-25); None: reference None.
    reference: Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID], str] | None = None
    # E24-S07, taggable types only (all three or none). `tag_authorize` replaces write_permission
    # for tag writes (write_guard and write_authorize never apply: D-31 keeps a past-draft document
    # taggable). `unit` is the document's BU/OU (None: org-wide groups only); `final` is True once
    # the document is past draft, when a required group may not be emptied.
    tag_authorize: (
        Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID, UUID | None], None] | None
    ) = None
    unit: Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID], UUID | None] | None = None
    final: Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID], bool] | None = None
    # `write_guard` again with the document row locked FOR SHARE, run in the transaction that
    # stores the file: the malware lookup before it can outlast a submit (E18-S13 P14).
    write_recheck: Callable[[psycopg.Connection[tuple[object, ...]], Scope, UUID], None] | None = (
        None
    )


REPUTATION_JOB = "attachment-reputation"
_ACCESS: dict[str, DocumentAccess] = {}


def _scoped(hook: Callable[..., Any]) -> Callable[..., Any]:
    def run(
        connection: psycopg.Connection[tuple[object, ...]], scope: Scope, *args: object
    ) -> object:
        with tenant_transaction(cast(RlsSession, connection), scope):
            return hook(connection, scope, *args)

    return run


def register_document_access(access: DocumentAccess) -> None:
    """E19-S12: routes call these hooks before any service opens a transaction, and the database
    refuses a query that has no tenant set, so each runs in its own tenant transaction."""
    hooks: dict[str, Any] = {
        field.name: _scoped(hook)
        for field in fields(access)
        if callable(hook := getattr(access, field.name))
    }
    _ACCESS[access.document_type] = replace(access, **hooks)


NOTE_FIELDS = tuple(NoteRead.model_fields)
NOTE_SQL = """SELECT n.id,n.author_id,i.email,i.display_name,n.body,n.visibility,n.locked,
 n.created_at,n.edited_at,n.version FROM note n JOIN identity i ON i.id=n.author_id"""
ATT_FIELDS = tuple(AttachmentRead.model_fields)
ATT_SQL = """SELECT a.id,a.document_type,a.document_id,v.version,
 (SELECT count(*) FROM attachment_version c WHERE c.org_id=a.org_id AND c.attachment_id=a.id),
 v.original_filename,v.display_name,v.media_type,v.size_bytes,v.sha256,v.scan_status,
 v.uploaded_by,i.email,i.display_name,v.uploaded_at,a.deleted_at FROM attachment a
 JOIN attachment_version v ON v.org_id=a.org_id AND v.attachment_id=a.id
 JOIN identity i ON i.id=v.uploaded_by"""


def external_notes_for(
    connection: psycopg.Connection[tuple[object, ...]],
    scope: Scope,
    document_type: str,
    document_ids: Sequence[UUID],
) -> list[NoteRead]:
    """Internal, no authorization. Only `shareable` notes, filtered in SQL, oldest first."""
    with tenant_transaction(cast(RlsSession, connection), scope):
        rows = (
            CollaborationRepository(connection, scope)
            .execute(
                NOTE_SQL + " WHERE n.org_id=%(org_id)s AND n.document_type=%(type)s "
                "AND n.document_id = ANY(%(ids)s) AND n.visibility='shareable' "
                "ORDER BY n.created_at, n.id",
                {"type": document_type, "ids": list(document_ids)},
            )
            .fetchall()
        )
    return [NoteRead.model_validate(dict(zip(NOTE_FIELDS, row, strict=True))) for row in rows]


class CollaborationService:
    def __init__(
        self,
        connection: psycopg.Connection[tuple[object, ...]],
        scope: Scope,
        actor_id: UUID | None = None,
        storage: Storage | None = None,
        scanner: Scanner | None = None,
        reputation: HashReputation | None = None,
    ) -> None:
        self.connection, self.scope, self.actor_id = connection, scope, actor_id
        self.repo = CollaborationRepository(connection, scope)
        self.storage = storage
        self.scanner = scanner or BasicChecksScanner()
        self.reputation = reputation  # None: the hash lookup is off (E19-S04 P2)

    def document_target(self, document_type: str, document_id: UUID) -> AuthorizationTarget:
        access = _ACCESS.get(document_type)
        if access is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return access.target(self.connection, self.scope, document_id)

    def authorize(
        self,
        request: Request,
        document_type: str,
        document_id: UUID,
        *,
        write: bool = False,
        target: AuthorizationTarget | None = None,
    ) -> None:
        target = target or self.document_target(document_type, document_id)
        access = _ACCESS[document_type]
        if write and access.write_authorize is not None:
            access.write_authorize(self.connection, self.scope, document_id, self.actor_id)
        elif not permits(
            request, access.write_permission if write else access.read_permission, target
        ):
            raise ProblemError(ErrorCode.FORBIDDEN)
        if write and access.write_guard is not None:
            access.write_guard(self.connection, self.scope, document_id)
        if not write and access.read_guard is not None:
            access.read_guard(self.connection, self.scope, document_id, self.actor_id)

    def _tag_access(
        self, document_type: str, document_id: UUID
    ) -> tuple[DocumentAccess, AuthorizationTarget]:
        access = _ACCESS.get(document_type)
        if access is None or access.unit is None or access.final is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        # a missing or foreign id is a 404; resolved once for the whole request
        return access, self.document_target(document_type, document_id)

    def tags(
        self, request: Request, document_type: str, document_id: UUID
    ) -> list[DocumentTagRead]:
        _, target = self._tag_access(document_type, document_id)
        self.authorize(request, document_type, document_id, target=target)
        return read_tags(
            self.connection,
            self.scope,
            document_type,
            document_id,
            lambda code: permits(request, code, target),
        )

    def set_tags(
        self, request: Request, document_type: str, document_id: UUID, body: DocumentTagsWrite
    ) -> list[DocumentTagRead]:
        # The lock comes first: a submission or a move to another project holds it until it commits,
        # so every permission below is judged on what it left (E18-S13 P6).
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            lock_tags(self.connection, self.scope, document_type, document_id)
            access, target = self._tag_access(document_type, document_id)
            self.authorize(request, document_type, document_id, target=target)
            if access.tag_authorize is not None:
                access.tag_authorize(self.connection, self.scope, document_id, self.actor_id)
            elif not permits(request, access.write_permission, target):
                raise ProblemError(ErrorCode.FORBIDDEN)
            assert access.final is not None and access.unit is not None
            return set_tags(
                self.connection,
                self.scope,
                AuditActor(ActorKind.USER, self.actor_id),
                document_type,
                document_id,
                unit_id=access.unit(self.connection, self.scope, document_id),
                groups=body.groups,
                permits=lambda code: permits(request, code, target),
                final=access.final(self.connection, self.scope, document_id),
            )

    def tag_options(
        self, request: Request, document_type: str, document_id: UUID
    ) -> DocumentTagOptions:
        access, target = self._tag_access(document_type, document_id)
        self.authorize(request, document_type, document_id, target=target)
        # the write path's own check, evaluated without writing
        try:
            if access.tag_authorize is not None:
                access.tag_authorize(self.connection, self.scope, document_id, self.actor_id)
                can_edit = True
            else:
                can_edit = permits(request, access.write_permission, target)
        except ProblemError as refused:
            if refused.code is not ErrorCode.FORBIDDEN:
                raise
            can_edit = False
        assert access.final is not None and access.unit is not None
        return document_tag_options(
            self.connection,
            self.scope,
            document_type,
            document_id,
            unit_id=access.unit(self.connection, self.scope, document_id),
            permits=lambda code: permits(request, code, target),
            can_edit=can_edit,
            final=access.final(self.connection, self.scope, document_id),
            can_manage_groups=permits(
                request,
                "master.manage",
                cast(AuthorizationTarget, OrgTarget.organization(self.scope.org_id)),
            ),
        )

    def linked_document(self, kind: str, id: UUID) -> tuple[str, UUID]:
        assert kind in {"note", "attachment"}
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self.repo.execute(
                f"SELECT document_type,document_id FROM {kind} "
                "WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": id},
            ).fetchone()
            if row is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            return cast(str, row[0]), cast(UUID, row[1])

    def _audit(
        self, action: str, kind: str, id: UUID, values: dict[str, object], *, refused: bool = False
    ) -> None:
        audit_event(
            cast(AuditConnection, self.connection),
            self.scope,
            # the reputation job has no person: a job actor, no id
            actor=AuditActor(ActorKind.USER if self.actor_id else ActorKind.JOB, self.actor_id),
            action=action,
            target_type=kind,
            target_id=id,
            outcome=Outcome.DENIED if refused else Outcome.SUCCESS,
            after=values,
        )

    @staticmethod
    def _audit_values(body: NoteCreate | NotePatch, mentioned: list[UUID]) -> dict[str, object]:
        values = body.model_dump(exclude_unset=True, exclude={"mentions"})
        if mentioned:
            values["mentions"] = [str(u) for u in mentioned]
        return values

    def _note(self, id: UUID, *, lock: bool = False) -> NoteRead:
        row = self.repo.execute(
            NOTE_SQL
            + " WHERE n.org_id=%(org_id)s AND n.id=%(id)s"
            + (" FOR UPDATE OF n" if lock else ""),
            {"id": id},
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return NoteRead.model_validate(dict(zip(NOTE_FIELDS, row, strict=True)))

    def _authorize_share(self, document_type: str, document_id: UUID) -> None:
        hook = _ACCESS[document_type].share_authorize
        if hook is not None:
            hook(self.connection, self.scope, document_id, self.actor_id)

    def can_read(self, document_type: str, document_id: UUID, identity_id: UUID) -> bool:
        """What GET .../notes would answer for this identity (no request in hand)."""
        try:
            target = self.document_target(document_type, document_id)
            access = _ACCESS[document_type]
            resolver = AuthorizationResolver(
                cast(AuthorizationConnection, self.connection), self.scope
            )
            who = IdentityId(identity_id)
            if not (
                resolver.check(who, "record.read", target).allowed
                and resolver.check(who, access.read_permission, target).allowed
            ):
                return False
            if access.read_guard is not None:
                access.read_guard(self.connection, self.scope, document_id, identity_id)
        except ProblemError:
            return False
        return True

    def _mentionable(self, mentions: Sequence[UUID]) -> list[UUID]:
        """Distinct mentions minus the author; 422 unless each is an active member."""
        wanted = set(mentions) - {self.actor_id}
        connection = cast(IdentityAuthorizationConnection, self.connection)
        if wanted - active_user_ids(connection, self.scope, list(wanted)):
            raise ProblemError(
                ErrorCode.VALIDATION_FAILED,
                detail="Mention only active members of this organization.",
                checks={"problem": "mention_not_member"},
                errors=(
                    ProblemFieldError(
                        field="mentions",
                        message="Mention only active members of this organization.",
                    ),
                ),
            )
        return sorted(wanted)

    def _notice(self, document_type: str, document_id: UUID) -> tuple[str, str | None]:
        access = _ACCESS[document_type]
        link = access.page.format(id=document_id) if access.page else "/"
        ref = (
            access.reference(self.connection, self.scope, document_id) if access.reference else None
        )
        return link, ref

    def _mention_notices(
        self, document_type: str, document_id: UUID, note_id: UUID, mentioned: list[UUID]
    ) -> None:
        link, reference = self._notice(document_type, document_id)
        notify(
            self.connection,
            self.scope,
            event="note.mentioned",
            recipients=mentioned,
            link=link,
            link_allowed=lambda u: self.can_read(document_type, document_id, u),
            reference=reference,
            context={},
            idempotency_key=f"note-mention:{note_id}",
        )

    def _follower_notices(
        self, document_type: str, document_id: UUID, note_id: UUID, skip: list[UUID]
    ) -> None:
        rows = self.repo.execute(
            "SELECT user_id FROM document_subscription WHERE org_id=%(org_id)s "
            "AND document_type=%(type)s AND document_id=%(doc)s",
            {"type": document_type, "doc": document_id},
        ).fetchall()
        # ponytail: one resolver check per subscriber per note; batch it past ~200 subscribers.
        followers = [
            u
            for (u,) in cast(list[tuple[UUID]], rows)
            if u != self.actor_id and u not in skip and self.can_read(document_type, document_id, u)
        ]
        link, reference = self._notice(document_type, document_id)
        notify(
            self.connection,
            self.scope,
            event="note.added",
            recipients=followers,
            link=link,
            link_allowed=None,
            reference=reference,
            context={},
            idempotency_key=f"note-added:{note_id}",
        )

    def subscription(
        self, request: Request, document_type: str, document_id: UUID, *, follow: bool = False
    ) -> SubscriptionRead:
        self.authorize(request, document_type, document_id)
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            if follow:
                row = self.repo.execute(
                    "INSERT INTO document_subscription(org_id,user_id,document_type,document_id) "
                    "VALUES(%(org_id)s,%(actor)s,%(type)s,%(doc)s) ON CONFLICT DO NOTHING "
                    "RETURNING user_id",
                    {"actor": self.actor_id, "type": document_type, "doc": document_id},
                ).fetchone()
                if row is not None:
                    self._audit(
                        "document.subscribe",
                        "document_subscription",
                        document_id,
                        {"document_type": document_type, "document_id": str(document_id)},
                    )
                return SubscriptionRead(subscribed=True)
            row = self.repo.execute(
                "SELECT 1 FROM document_subscription WHERE org_id=%(org_id)s AND user_id=%(actor)s "
                "AND document_type=%(type)s AND document_id=%(doc)s",
                {"actor": self.actor_id, "type": document_type, "doc": document_id},
            ).fetchone()
            return SubscriptionRead(subscribed=row is not None)

    def unsubscribe(self, document_type: str, document_id: UUID) -> None:
        """Self-scoped: the SQL predicate is the authorization; a revoked member may leave."""
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self.repo.execute(
                "DELETE FROM document_subscription WHERE org_id=%(org_id)s AND user_id=%(actor)s "
                "AND document_type=%(type)s AND document_id=%(doc)s RETURNING user_id",
                {"actor": self.actor_id, "type": document_type, "doc": document_id},
            ).fetchone()
            if row is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            self._audit(
                "document.unsubscribe",
                "document_subscription",
                document_id,
                {"document_type": document_type, "document_id": str(document_id)},
            )

    def notes(self, request: Request, document_type: str, document_id: UUID) -> list[NoteRead]:
        self.authorize(request, document_type, document_id)
        return self.notes_unchecked(document_type, document_id)

    def notes_unchecked(self, document_type: str, document_id: UUID) -> list[NoteRead]:
        """Internal, no authorization: the caller must already have checked read access."""
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            rows = self.repo.execute(
                NOTE_SQL + " WHERE n.org_id=%(org_id)s AND "
                "n.document_type=%(type)s AND n.document_id=%(doc)s "
                "ORDER BY n.created_at DESC,n.id DESC",
                {"type": document_type, "doc": document_id},
            ).fetchall()
            return [
                NoteRead.model_validate(dict(zip(NOTE_FIELDS, row, strict=True))) for row in rows
            ]

    def add_note(
        self, request: Request, document_type: str, document_id: UUID, body: NoteCreate
    ) -> NoteRead:
        self.authorize(request, document_type, document_id)
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            if body.visibility == "shareable":
                self._authorize_share(document_type, document_id)
            mentioned = self._mentionable(body.mentions)
            id = uuid4()
            self.repo.execute(
                "INSERT INTO note(id,org_id,document_type,document_id,author_id,body,visibility) "
                "VALUES(%(id)s,%(org_id)s,%(type)s,%(doc)s,%(actor)s,%(body)s,%(visibility)s)",
                body.model_dump(exclude={"mentions"})
                | {"id": id, "type": document_type, "doc": document_id, "actor": self.actor_id},
            )
            self._audit("note.create", "note", id, self._audit_values(body, mentioned))
            if mentioned:
                self._mention_notices(document_type, document_id, id, mentioned)
            self._follower_notices(document_type, document_id, id, mentioned)
            return self._note(id)

    def edit_note(
        self, request: Request, id: UUID, body: NotePatch, version: str | None
    ) -> NoteRead:
        document_type, document_id = self.linked_document("note", id)
        self.authorize(request, document_type, document_id)
        if version is None:
            raise ProblemError(
                ErrorCode.BAD_REQUEST, detail="Supply If-Match with the note version."
            )
        try:
            expected = int(version.strip('"'))
        except ValueError:
            raise ProblemError(
                ErrorCode.BAD_REQUEST, detail="If-Match must contain an integer version."
            ) from None
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            before = self._note(id, lock=True)
            if before.author_id != self.actor_id:
                raise ProblemError(ErrorCode.FORBIDDEN)
            if before.locked:
                raise ProblemError(
                    ErrorCode.CONFLICT,
                    detail="This note is locked as rationale and cannot be edited.",
                    checks={"problem": "note_locked"},
                )
            if before.version != expected:
                raise ProblemError(
                    ErrorCode.CONFLICT,
                    detail="The note changed. Reload it before editing.",
                    checks={"problem": "stale_version"},
                )
            if any(value is None for value in body.model_dump(exclude_unset=True).values()):
                raise ProblemError(
                    ErrorCode.VALIDATION_FAILED, detail="Body and visibility cannot be null."
                )
            if (body.visibility or before.visibility) == "shareable":
                self._authorize_share(document_type, document_id)
            mentioned = self._mentionable(body.mentions)
            self.repo.execute(
                "INSERT INTO note_revision(org_id,note_id,body,visibility,edited_by) "
                "VALUES(%(org_id)s,%(id)s,%(body)s,%(visibility)s,%(actor)s)",
                {
                    "id": id,
                    "body": before.body,
                    "visibility": before.visibility,
                    "actor": self.actor_id,
                },
            )
            self.repo.execute(
                "UPDATE note SET body=%(body)s,visibility=%(visibility)s,version=version+1,"
                "edited_at=now() WHERE org_id=%(org_id)s AND id=%(id)s",
                {
                    "id": id,
                    "body": body.body if body.body is not None else before.body,
                    "visibility": body.visibility or before.visibility,
                },
            )
            self._audit("note.edit", "note", id, self._audit_values(body, mentioned))
            if mentioned:
                self._mention_notices(document_type, document_id, id, mentioned)
            return self._note(id)

    def revisions(self, request: Request, id: UUID) -> list[NoteRevisionRead]:
        self.authorize(request, *self.linked_document("note", id))
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            rows = self.repo.execute(
                "SELECT id,body,visibility,edited_by,edited_at FROM note_revision "
                "WHERE org_id=%(org_id)s AND note_id=%(id)s ORDER BY id",
                {"id": id},
            ).fetchall()
            return [
                NoteRevisionRead.model_validate(
                    dict(zip(NoteRevisionRead.model_fields, row, strict=True))
                )
                for row in rows
            ]

    def _attachment(self, id: UUID, version: int | None = None) -> AttachmentRead:
        row = self.repo.execute(
            ATT_SQL + " WHERE a.org_id=%(org_id)s AND a.id=%(id)s "
            "AND (%(version)s::int IS NULL OR v.version=%(version)s) "
            "ORDER BY v.version DESC LIMIT 1",
            {"id": id, "version": version},
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return AttachmentRead.model_validate(dict(zip(ATT_FIELDS, row, strict=True)))

    def attachments(
        self, request: Request, document_type: str, document_id: UUID
    ) -> list[AttachmentRead]:
        self.authorize(request, document_type, document_id)
        return self.attachments_unchecked(document_type, document_id)

    def attachments_unchecked(self, document_type: str, document_id: UUID) -> list[AttachmentRead]:
        """Internal, no authorization: the caller must already have checked read access."""
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            rows = self.repo.execute(
                "SELECT id FROM attachment WHERE org_id=%(org_id)s "
                "AND document_type=%(type)s AND document_id=%(doc)s "
                "ORDER BY created_at DESC,id",
                {"type": document_type, "doc": document_id},
            ).fetchall()
            return [self._attachment(cast(UUID, row[0])) for row in rows]

    def upload(
        self,
        request: Request,
        document_type: str,
        document_id: UUID,
        upload: MultipartUpload,
        id: UUID | None = None,
        answer: ReputationAnswer | None = None,
    ) -> AttachmentRead:
        self.authorize(request, document_type, document_id, write=True)
        return self._store(document_type, document_id, upload, id, answer)

    def reputation_answer(self, upload: MultipartUpload) -> ReputationAnswer | None:
        """The lookup alone (None: off), for a caller that must run it before opening its own
        transaction and pass the answer to `upload`."""
        return self.reputation.lookup(upload.checksum) if self.reputation else None

    def store_demo_evidence(
        self, document_type: str, document_id: UUID, upload: MultipartUpload
    ) -> AttachmentRead:
        """The demo seed has no request to authorize; refused outside a demo tenant (TEN-011)."""
        connection = cast(IdentityAuthorizationConnection, self.connection)
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            if not organization_is_demo(connection, self.scope.org_id):
                raise ProblemError(ErrorCode.FORBIDDEN)
        return self._store(document_type, document_id, upload)

    def _refuse(
        self,
        target: UUID,
        upload: MultipartUpload,
        reason: str | None,
        problem: str,
        *,
        reason_code: str | None = None,
    ) -> NoReturn:
        # A failed POST rolls back the idempotency transaction. Retain the refusal
        # on a separate tenant transaction, without any attachment rows or object.
        with psycopg.connect(
            self.connection.info.dsn, password=self.connection.info.password
        ) as audit_connection:
            audit_service = CollaborationService(audit_connection, self.scope, self.actor_id)
            with tenant_transaction(cast(RlsSession, audit_connection), self.scope):
                audit_service._audit(
                    "attachment.refused",
                    "attachment",
                    target,
                    {
                        "name": upload.file_name,
                        "size": len(upload.data),
                        "sha256": upload.checksum,
                        "reason": reason_code or reason,
                    },
                    refused=True,
                )
        raise ProblemError(ErrorCode.VALIDATION_FAILED, detail=reason, checks={"problem": problem})

    def _store(
        self,
        document_type: str,
        document_id: UUID,
        upload: MultipartUpload,
        id: UUID | None = None,
        answer: ReputationAnswer | None = None,
    ) -> AttachmentRead:
        """Scan and keep a file. Callers authorize first."""
        result = self.scanner.scan(upload.data, filename=upload.file_name)
        if result.verdict == "rejected":
            self._refuse(id or document_id, upload, result.reason, "unsupported_file")
        status = "basic_checks_passed"
        if self.reputation is not None or answer is not None:
            # Before any tenant transaction of our own, so no plan, attachment or document row is
            # locked while waiting.
            # ponytail: one pooled connection held up to 5 s per upload; store every upload as
            # pending and look up only in the job if that hurts.
            answer = answer or self.reputation_answer(upload)
            if answer == "known_malware":
                self._refuse(
                    id or document_id,
                    upload,
                    "This file matches known malware and was not stored.",
                    "known_malware",
                    reason_code="known_malware",
                )
            if answer == "unavailable":
                status = "pending"
        assert result.media_type is not None and self.storage is not None
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            access = _ACCESS.get(document_type)
            if access is not None and access.write_recheck is not None:
                access.write_recheck(self.connection, self.scope, document_id)
            if id is not None:
                row = self.repo.execute(
                    "SELECT deleted_at FROM attachment WHERE org_id=%(org_id)s "
                    "AND id=%(id)s FOR UPDATE",
                    {"id": id},
                ).fetchone()
                if row is None or row[0] is not None:
                    raise ProblemError(ErrorCode.NOT_FOUND)
                version = self._attachment(id).version + 1
            else:
                id, version = uuid4(), 1
            if uploads_paused(self.connection):
                raise ProblemError(
                    ErrorCode.SERVICE_UNAVAILABLE,
                    detail="Uploads are paused: storage is full. Nothing was lost. "
                    "Ask your administrator.",
                )
            assert_within(self.connection, self.scope.org_id, "storage", adding=len(upload.data))
            key = opaque_storage_key()
            put_pending(
                self.connection,
                self.scope,
                self.storage,
                key,
                upload.data,
                content_type=result.media_type,
            )
            settle_pending(self.connection, self.scope, key)
            if version == 1:
                self.repo.execute(
                    "INSERT INTO attachment(id,org_id,document_type,document_id,created_by) "
                    "VALUES(%(id)s,%(org_id)s,%(type)s,%(doc)s,%(actor)s)",
                    {"id": id, "type": document_type, "doc": document_id, "actor": self.actor_id},
                )
            version_id = uuid4()
            self.repo.execute(
                "INSERT INTO attachment_version(id,org_id,attachment_id,version,original_filename,"
                "display_name,storage_key,media_type,size_bytes,sha256,scan_status,uploaded_by) "
                "VALUES(%(vid)s,%(org_id)s,%(id)s,%(version)s,%(name)s,%(display)s,%(key)s,"
                "%(media)s,%(size)s,%(sha)s,%(status)s,%(actor)s)",
                {
                    "vid": version_id,
                    "status": status,
                    "id": id,
                    "version": version,
                    "name": upload.file_name,
                    "display": safe_name(upload.file_name),
                    "key": key,
                    "media": result.media_type,
                    "size": len(upload.data),
                    "sha": upload.checksum,
                    "actor": self.actor_id,
                },
            )
            self._audit(
                "attachment.upload",
                "attachment",
                id,
                {"version": version, "size": len(upload.data)},
            )
            if status == "pending":  # same transaction as the rows; the job retries the lookup
                JobQueue(cast(JobConnection, self.connection), self.scope).enqueue(
                    REPUTATION_JOB, {"version_id": str(version_id)}
                )
            return self._attachment(id)

    def pending_hash(self, version_id: UUID) -> str | None:
        """The SHA-256 of a version still `pending`; None for any other state or a foreign id."""
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self.repo.execute(
                "SELECT sha256 FROM attachment_version WHERE org_id=%(org_id)s "
                "AND id=%(id)s AND scan_status='pending'",
                {"id": version_id},
            ).fetchone()
        return cast(str, row[0]) if row else None

    def apply_reputation(self, version_id: UUID, answer: ReputationAnswer) -> bool:
        """Settle a `pending` version; one no longer pending changes nothing."""
        assert answer != "unavailable"
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self.repo.execute(
                "SELECT v.scan_status,v.attachment_id,v.uploaded_by,a.document_type,a.document_id "
                "FROM attachment_version v JOIN attachment a ON a.org_id=v.org_id "
                "AND a.id=v.attachment_id WHERE v.org_id=%(org_id)s AND v.id=%(id)s "
                "FOR UPDATE OF v",
                {"id": version_id},
            ).fetchone()
            if row is None or row[0] != "pending":
                return False
            _, attachment_id, uploader, document_type, document_id = cast(
                tuple[str, UUID, UUID, str, UUID], row
            )
            quarantined = answer == "known_malware"
            status = "quarantined" if quarantined else "basic_checks_passed"
            self.repo.execute(
                "UPDATE attachment_version SET scan_status=%(status)s "
                "WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": version_id, "status": status},
            )
            self._audit(
                "attachment.quarantined" if quarantined else "attachment.scan_passed",
                "attachment",
                attachment_id,
                {"version_id": str(version_id), "scan_status": status},
            )
            if quarantined:
                link, reference = self._notice(document_type, document_id)
                notify(
                    self.connection,
                    self.scope,
                    event="attachment.quarantined",
                    recipients=[uploader],
                    link=link,
                    link_allowed=lambda u: self.can_read(document_type, document_id, u),
                    reference=reference,
                    context={},
                    idempotency_key=f"attachment-quarantined:{version_id}",
                )
        return True

    def upload_version(self, request: Request, id: UUID, upload: MultipartUpload) -> AttachmentRead:
        return self.upload(request, *self.linked_document("attachment", id), upload, id)

    def content(
        self, request: Request, id: UUID, version: int | None
    ) -> tuple[AttachmentRead, bytes]:
        self.authorize(request, *self.linked_document("attachment", id))
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self._attachment(id, version)
            if row.deleted_at is not None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            if row.scan_status not in {"basic_checks_passed", "clean"}:
                raise ProblemError(
                    ErrorCode.CONFLICT,
                    detail=f"This file is {row.scan_status} and cannot be opened. "
                    "Ask an administrator for help.",
                    checks={"problem": "file_unavailable"},
                )
            key = self.repo.execute(
                "SELECT storage_key FROM attachment_version WHERE org_id=%(org_id)s "
                "AND attachment_id=%(id)s AND version=%(version)s",
                {"id": id, "version": row.version},
            ).fetchone()
            assert key is not None and self.storage is not None
            # ponytail: 10 MiB fits in memory; use streaming Storage.get when the cap rises.
            data = self.storage.get(cast(str, key[0]))
            self._audit(
                "attachment.download",
                "attachment",
                id,
                {"version": row.version, "size": row.size_bytes},
            )
            return row, data

    def delete(self, request: Request, id: UUID) -> None:
        self.authorize(request, *self.linked_document("attachment", id), write=True)
        with tenant_transaction(cast(RlsSession, self.connection), self.scope):
            row = self.repo.execute(
                "UPDATE attachment SET deleted_at=now(),deleted_by=%(actor)s "
                "WHERE org_id=%(org_id)s AND id=%(id)s AND deleted_at IS NULL RETURNING id",
                {"id": id, "actor": self.actor_id},
            ).fetchone()
            if row is not None:
                # ponytail: retain all objects; add a purge job after a retention policy is decided.
                self._audit("attachment.delete", "attachment", id, {})


def lock_note(
    connection: psycopg.Connection[tuple[object, ...]], scope: Scope, note_id: UUID
) -> None:
    with tenant_transaction(cast(RlsSession, connection), scope):
        repo = CollaborationRepository(connection, scope)
        row = repo.execute(
            "UPDATE note SET locked=true WHERE org_id=%(org_id)s AND id=%(id)s RETURNING id",
            {"id": note_id},
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
