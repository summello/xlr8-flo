"""Retry the hash lookup for uploads stored `pending` (E19-S04)."""

import logging
from collections.abc import Callable
from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.jobs.queue import Job
from flo.kernel.jobs.runner import JobHandler, TransientJobError
from flo.kernel.ports.scan import HashReputation
from flo.kernel.tenancy.context import Scope
from flo.modules.collaboration.service import REPUTATION_JOB, CollaborationService

JOB_KIND = REPUTATION_JOB
logger = logging.getLogger(__name__)


def job_handler(
    connection_factory: Callable[[], psycopg.Connection[tuple[object, ...]]],
    lookup_factory: Callable[[], HashReputation | None],
) -> JobHandler:
    def handle(job: Job) -> None:
        scope, version_id = Scope(job.org_id), UUID(str(job.payload["version_id"]))
        with connection_factory() as connection:
            service = CollaborationService(connection, scope)
            sha = service.pending_hash(version_id)
            connection.commit()  # no transaction of ours is open while the provider answers
            if sha is None:  # a re-run after it settled changes nothing
                return
            lookup = lookup_factory()
            answer = lookup.lookup(sha) if lookup is not None else "unavailable"
            if answer != "unavailable":
                service.apply_reputation(version_id, answer)
                connection.commit()
                return
        if job.attempts < job.max_attempts:
            raise TransientJobError("hash reputation lookup unavailable")
        logger.error(
            "business_monitor=attachment_scan_stuck org_id=%s version_id=%s "
            "runbook=docs/ops/attachment-scanning.md",
            job.org_id,
            version_id,
            extra={
                "business_monitor": "attachment_scan_stuck",
                "org_id": str(job.org_id),
                "version_id": str(version_id),
            },
        )

    return cast(JobHandler, handle)
