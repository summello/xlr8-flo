#!/usr/bin/env python3
"""OPS-003 restore drill checks, run against a database restored from a backup.

`check` reconciles every tenant and samples attachment objects; `verify` hashes the downloaded
sample. The drill database is throwaway and the connection its superuser, so RLS does not apply:
every per-tenant query filters org_id explicitly. Output carries counts and keys, never content.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from pathlib import Path
from typing import cast
from uuid import UUID

import psycopg

from flo.kernel.tenancy.context import Scope
from flo.modules.budget.reconcile import reconcile_org
from flo.modules.ops.service import KEPT_ATTACHMENTS

# Fixed table names: one global count(*) each, never per tenant (superuser bypasses RLS).
COUNTED = ("project", "ledger_entry", "purchase_order", "audit_log", "attachment_version")


def check(database_url: str, sample: int, out: Path) -> int:
    with psycopg.connect(database_url, autocommit=True) as conn:
        orgs = [cast(UUID, r[0]) for r in conn.execute("SELECT org_id FROM organization_code")]
        runs = [reconcile_org(conn, Scope(org)) for org in orgs]
        bad = conn.execute(
            "SELECT org_id, status, drift_rows FROM reconcile_run "
            "WHERE id = ANY(%s) AND (status = 'failed' OR drift_rows > 0)",
            (runs,),
        ).fetchall()
        drift = conn.execute(
            "SELECT COALESCE(sum(drift_rows), 0) FROM reconcile_run WHERE id = ANY(%s)", (runs,)
        ).fetchone()
        counts = {
            t: cast(tuple[int], conn.execute(f"SELECT count(*) FROM {t}").fetchone())[0]  # noqa: S608
            for t in COUNTED
        }
        rows = conn.execute(
            # A tenant deletion removed these objects (backup_keys.sql leaves them out too).
            "SELECT v.storage_key, v.sha256, v.size_bytes FROM attachment_version v "
            "JOIN attachment a ON a.org_id = v.org_id AND a.id = v.attachment_id "
            "WHERE NOT (a.org_id IN (SELECT org_id FROM tenant_deletion) "
            "AND a.document_type <> ALL(%s)) "
            "ORDER BY random() LIMIT %s",
            (list(KEPT_ATTACHMENTS), sample),
        ).fetchall()
    out.write_text(
        json.dumps([{"storage_key": k, "sha256": s, "size_bytes": n} for k, s, n in rows])
    )
    print(
        json.dumps(
            counts
            | {
                "organizations": len(orgs),
                "drift_rows": int(cast(tuple[int], drift)[0]),
                "sampled": len(rows),
            }
        )
    )
    for org, status, rows_ in bad:
        print(f"reconcile failed: org={org} status={status} drift_rows={rows_}", file=sys.stderr)
    return 1 if bad else 0


def verify(sample: Path, directory: Path) -> int:
    entries = json.loads(sample.read_text())
    failed = 0
    for e in entries:
        path = directory / e["storage_key"]
        data = path.read_bytes() if path.is_file() else None
        if (
            data is None
            or len(data) != e["size_bytes"]
            or hashlib.sha256(data).hexdigest() != e["sha256"].strip()
        ):
            print(f"attachment mismatch or missing: {e['storage_key']}", file=sys.stderr)
            failed += 1
    print(json.dumps({"sampled": len(entries), "verified": len(entries) - failed}))
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    c = sub.add_parser("check")
    c.add_argument("--database-url", required=True)
    c.add_argument("--sample", type=int, default=50)
    c.add_argument("--out", type=Path, required=True)
    v = sub.add_parser("verify")
    v.add_argument("--sample", type=Path, required=True)
    v.add_argument("--dir", type=Path, required=True)
    a = parser.parse_args(argv)
    if a.command == "check":
        return check(a.database_url, a.sample, a.out)
    return verify(a.sample, a.dir)


if __name__ == "__main__":
    sys.exit(main())
