"""Fill an empty LOCAL database to the PERF-006 reference volumes (docs/claude-plan.md 2.3).

Set-based SQL (generate_series) over 10 organizations, one holding half of every volume (the worst
case that is measured). Everything the application keeps in step by code (project balances, the
numbering counters, plan limits, reporting summaries) is written here too, then checked.

    python -m perf.seed [--scale 1.0]      # from apps/api; DATABASE_URL must be local
"""

from __future__ import annotations

import argparse
import asyncio
import base64
import hashlib
import os
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import cast
from uuid import UUID, uuid4

import psycopg
from psycopg.conninfo import conninfo_to_dict

from flo.api.document_types import register_document_types
from flo.kernel.config import Settings
from flo.kernel.identity import IdentityConnection, IdentityId, build_local_identity_provider
from flo.kernel.identity.hashing import build_argon2_hasher
from flo.kernel.identity.mfa import SecretCipher
from flo.kernel.logging import correlation_context
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.schemas import WorkflowCreate, WorkflowVersionWrite
from flo.modules.approvals.service import WorkflowService
from flo.modules.budget.reconcile import reconcile_org
from flo.modules.identity.service import (
    AuthorizationTarget,
    IdentityAuthorizationConnection,
    IdentityAuthorizationService,
    ScopeType,
    add_identity_membership,
)
from flo.modules.org.bootstrap import bootstrap
from flo.modules.org.plans import set_limit
from flo.modules.org.schemas import MasterCreate, OrgAddressCreate, OrgUnitCreate
from flo.modules.org.service import OrgService
from flo.modules.reporting.summaries import refresh_org

Conn = psycopg.Connection[tuple[object, ...]]

LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1", "postgres")  # postgres: the compose service
ORGS = 10
LARGE_SHARE = 0.5
USERS = 40  # organization administrators of the large organization: the concurrent sessions
PASSWORD = "perf baseline local passphrase"  # disposable; the database is local and throwaway
START = date(2020, 1, 1)
YEAR = date.today().year
# PERF-006 volumes at scale 1.0 (section 2.3), whole installation
VOLUMES = {
    "projects": 5_000,
    "ledger": 150_000,
    "requisitions": 6_000,
    "rfqs": 3_000,
    "pos": 4_000,
    "attachments": 20_000,
    "vendors": 1_000,
}
ATTACHMENT_BYTES = 6_000_000_000 // VOLUMES["attachments"]  # 6 GB of metadata, no real object
IMPORT_ROWS = 10_000  # the largest import, loaded by the harness: head-room for max_projects


class RefusedHost(Exception):
    """The database is not a local one; the seed never writes to a remote database."""


def refuse_reason(database_url: str | None) -> str | None:
    """Why this database is not a local one, or None. Reads the raw URL, never Settings. libpq
    lets ?host= and ?hostaddr= override the authority, so the parsed conninfo is what is checked."""
    if not database_url:
        return "refused: DATABASE_URL is not set; point it at the local stack (flo up)."
    try:
        info = conninfo_to_dict(database_url)
    except psycopg.ProgrammingError:
        info = {}
    # A missing host would fall back to PGHOST or a socket, which this check cannot see.
    hosts = [h for key in ("host", "hostaddr") for h in str(info.get(key) or "").split(",") if h]
    if not info.get("host") or any(h not in LOCAL_HOSTS for h in hosts):
        return "refused: DATABASE_URL host is not local; the perf seed only runs locally."
    return None


@dataclass(frozen=True)
class OrgPlan:
    code: str
    projects: int
    ledger_per_project: int
    requisitions: int
    rfqs: int
    pos: int
    attachments: int
    vendors: int


def plans(scale: float) -> list[OrgPlan]:
    """Per-organization counts: org 0 holds LARGE_SHARE, the rest split what is left."""
    out: list[OrgPlan] = []
    for index in range(ORGS):
        share = LARGE_SHARE if index == 0 else (1 - LARGE_SHARE) / (ORGS - 1)

        def part(name: str, share: float = share) -> int:
            return max(1, round(VOLUMES[name] * scale * share))

        projects = part("projects")
        requisitions = max(part("requisitions"), part("pos"))
        pos = part("pos")
        rfqs = min(part("rfqs"), pos)
        out.append(
            OrgPlan(
                code=f"PERF{index}",
                projects=projects,
                ledger_per_project=max(2, round(part("ledger") / projects)),
                requisitions=requisitions,
                rfqs=rfqs,
                pos=pos,
                attachments=max(part("attachments"), rfqs),
                vendors=part("vendors"),
            )
        )
    return out


def admin_email(code: str) -> str:
    return f"admin@{code.lower()}.example.com"


def user_email(number: int) -> str:
    return f"user{number}@perf0.example.com"


def totp_secret(number: int) -> str:
    """Known local TOTP secret of seeded user `number` (a disposable, local-only credential)."""
    return base64.b32encode(hashlib.sha256(f"perf-user-{number}".encode()).digest()[:20]).decode()


def _first(conn: Conn, query: str, params: tuple[object, ...] = ()) -> object:
    row = conn.execute(query, params).fetchone()
    assert row is not None
    return row[0]


def _bulk(conn: Conn, org_id: UUID, unit_id: UUID, admin: UUID, p: OrgPlan) -> None:
    """One organization's volumes. Every statement is one INSERT ... SELECT generate_series."""
    args = {"org": org_id, "bu": unit_id, "admin": admin, "year": YEAR}
    # Projects: active, one per number; root_id/depth come from the project_hierarchy trigger.
    conn.execute(
        "INSERT INTO project (id, org_id, bu_id, number, name, status, owner_id, department_code, "
        "ledger_account_code, currency, created_by) "
        "SELECT gen_random_uuid(), %(org)s, %(bu)s, "
        "'PRJ-' || %(year)s || '-' || lpad(i::text, 4, '0'), "
        "'Capital project ' || i, 'active', %(admin)s, 'OPS', '6100', 'USD', %(admin)s "
        "FROM generate_series(1, %(n)s) i",
        args | {"n": p.projects},
    )
    conn.execute(  # the application registers each project's containment for authorization
        "INSERT INTO authorization_scope (org_id, scope_type, scope_id, parent_scope_type, "
        "parent_scope_id) SELECT org_id, 'project', id, 'bu', bu_id FROM project "
        "WHERE org_id = %(org)s",
        args,
    )
    # Ledger: per project one allocation, then reservations / commitments / actuals in turn. Only
    # the allocation is manual-with-reason; the others name the project as their source.
    conn.execute(
        "INSERT INTO ledger_entry (org_id, bu_id, project_id, entry_type, bucket, amount, "
        "currency, "
        "source_type, source_id, department_code, ledger_account_code, effective_date, actor_id, "
        "reason) "
        "SELECT %(org)s, %(bu)s, pr.id, t.entry_type::ledger_type, t.bucket::ledger_bucket, "
        "t.amount, 'USD', t.source_type, CASE WHEN t.j = 1 THEN NULL ELSE pr.id END, "
        "'OPS', '6100', "
        "DATE '2026-01-01' + (t.j %% 300), %(admin)s, "
        "CASE WHEN t.j = 1 THEN 'Seeded allocation' END "
        "FROM project pr CROSS JOIN LATERAL ("
        "  SELECT j, "
        "    CASE WHEN j = 1 THEN 'allocation' WHEN j %% 3 = 2 THEN 'reservation' "
        "         WHEN j %% 3 = 0 THEN 'commitment' ELSE 'actual' END AS entry_type, "
        "    CASE WHEN j = 1 THEN 'allocated' WHEN j %% 3 = 2 THEN 'reserved' "
        "         WHEN j %% 3 = 0 THEN 'committed' ELSE 'actual' END AS bucket, "
        "    CASE WHEN j = 1 THEN 100000000.0000 ELSE 1000.0000 + j END AS amount, "
        "    CASE WHEN j = 1 THEN 'manual' ELSE 'requisition' END AS source_type "
        "  FROM generate_series(1, %(per)s) j) t "
        "WHERE pr.org_id = %(org)s",
        args | {"per": p.ledger_per_project},
    )
    # The application keeps project_balance in step by code (no trigger): do the same, in SQL.
    conn.execute(
        "INSERT INTO project_balance (project_id, org_id, bu_id, currency, allocated, reserved, "
        "committed, actual) "
        "SELECT pr.id, pr.org_id, pr.bu_id, 'USD', "
        "COALESCE(SUM(e.amount) FILTER (WHERE e.bucket = 'allocated'), 0), "
        "COALESCE(SUM(e.amount) FILTER (WHERE e.bucket = 'reserved'), 0), "
        "COALESCE(SUM(e.amount) FILTER (WHERE e.bucket = 'committed'), 0), "
        "COALESCE(SUM(e.amount) FILTER (WHERE e.bucket = 'actual'), 0) "
        "FROM project pr LEFT JOIN ledger_entry e ON e.project_id = pr.id AND e.org_id = pr.org_id "
        "WHERE pr.org_id = %(org)s GROUP BY pr.id, pr.org_id, pr.bu_id",
        args,
    )
    # One reportable project dimension (the dashboard's "Break down by"), six tags, every project
    # tagged round-robin, so GET /reporting/breakdown has something to group.
    conn.execute(
        "INSERT INTO label_group (id, org_id, name, selection, document_types, reportable, "
        "created_by) VALUES (gen_random_uuid(), %(org)s, 'Region', 'single', "
        "ARRAY['project'], true, %(admin)s)",
        args,
    )
    conn.execute(
        "INSERT INTO label_tag (id, org_id, group_id, name, created_by) "
        "SELECT gen_random_uuid(), %(org)s, g.id, 'Region ' || i, %(admin)s "
        "FROM label_group g, generate_series(1, 6) i WHERE g.org_id = %(org)s",
        args,
    )
    conn.execute(
        "INSERT INTO document_tag (org_id, document_type, document_id, group_id, tag_id) "
        "SELECT %(org)s, 'project', pr.id, t.group_id, t.id FROM "
        "(SELECT id, row_number() OVER (ORDER BY number) AS rn FROM project "
        " WHERE org_id = %(org)s) pr "
        "JOIN (SELECT id, group_id, row_number() OVER (ORDER BY name) AS rn FROM label_tag "
        "      WHERE org_id = %(org)s) t ON t.rn = (pr.rn %% 6) + 1",
        args,
    )
    conn.execute(
        "INSERT INTO vendor (id, org_id, number, trading_name, legal_name, status, availability, "
        "created_by) SELECT gen_random_uuid(), %(org)s, 'V-' || lpad(i::text, 6, '0'), "
        "'Vendor ' || i, 'Vendor ' || i || ' LLC', 'active', 'global', %(admin)s "
        "FROM generate_series(1, %(n)s) i",
        args | {"n": p.vendors},
    )
    # Requisitions: the first `pos` back purchase orders (open for purchase), the rest are drafts.
    conn.execute(
        "INSERT INTO requisition (id, org_id, number, title, standalone, project_id, bu_id, "
        "requester_id, estimate, currency, status, created_by, last_line_no, department_code, "
        "ledger_account_code) "
        "SELECT gen_random_uuid(), %(org)s, 'REQ-' || lpad(i::text, 5, '0'), 'Requisition ' || i, "
        "false, pr.id, %(bu)s, %(admin)s, 1000, 'USD', "
        "CASE WHEN i <= %(pos)s THEN 'open_for_purchase' ELSE 'draft' END, %(admin)s, 1, "
        "'OPS', '6100' "
        "FROM generate_series(1, %(n)s) i "
        "JOIN (SELECT id, row_number() OVER (ORDER BY number) AS rn FROM project "
        "      WHERE org_id = %(org)s) pr ON pr.rn = ((i - 1) %% %(projects)s) + 1",
        args | {"n": p.requisitions, "pos": p.pos, "projects": p.projects},
    )
    conn.execute(
        "INSERT INTO requisition_line (id, org_id, requisition_id, line_no, line_type, "
        "description, "
        "quantity, uom_code, unit_price, amount, currency, ordered_qty) "
        "SELECT gen_random_uuid(), org_id, id, 1, 'item', 'Seeded line', 10, 'EA', 100, 1000, "
        "'USD', CASE WHEN status = 'open_for_purchase' THEN 10 ELSE 0 END "
        "FROM requisition WHERE org_id = %(org)s",
        args,
    )
    # Attachments: the first `rfqs` carry bid evidence; the rest hang off requisitions.
    conn.execute(
        "CREATE TEMP TABLE seed_att ON COMMIT DROP AS "
        "SELECT gen_random_uuid() AS id, i FROM generate_series(1, %(n)s) i",
        {"n": p.attachments},
    )
    conn.execute(
        "INSERT INTO attachment (id, org_id, document_type, document_id, created_by) "
        "SELECT a.id, %(org)s, CASE WHEN a.i <= %(rfqs)s THEN 'rfq' ELSE 'requisition' END, "
        "gen_random_uuid(), %(admin)s FROM seed_att a",
        args | {"rfqs": p.rfqs},
    )
    conn.execute(
        "INSERT INTO attachment_version (id, org_id, attachment_id, version, original_filename, "
        "display_name, storage_key, media_type, size_bytes, sha256, scan_status, uploaded_by) "
        "SELECT gen_random_uuid(), %(org)s, a.id, 1, 'file' || a.i || '.pdf', 'file' || a.i, "
        "'perf/' || a.id, 'application/pdf', %(bytes)s, md5(a.id::text) || md5(a.i::text), "
        "'clean', %(admin)s FROM seed_att a",
        args | {"bytes": ATTACHMENT_BYTES},
    )
    # RFQ -> bid -> award -> PO, one chain per RFQ; POs beyond the RFQs reuse an award.
    conn.execute(
        "CREATE TEMP TABLE seed_rfq ON COMMIT DROP AS "
        "SELECT n.i, gen_random_uuid() AS rfq_id, gen_random_uuid() AS line_id, "
        "gen_random_uuid() AS bid_id, gen_random_uuid() AS award_id, v.id AS vendor_id, "
        "r.id AS req_id, l.id AS req_line_id, att.id AS att_id "
        "FROM generate_series(1, %(n)s) n(i) "
        "JOIN (SELECT id, row_number() OVER (ORDER BY number) AS rn FROM vendor "
        "      WHERE org_id = %(org)s) v ON v.rn = ((n.i - 1) %% %(vendors)s) + 1 "
        "JOIN (SELECT id, row_number() OVER (ORDER BY number) AS rn FROM requisition "
        "      WHERE org_id = %(org)s) r ON r.rn = n.i "
        "JOIN requisition_line l ON l.requisition_id = r.id "
        "JOIN seed_att att ON att.i = n.i",
        args | {"n": p.rfqs, "vendors": p.vendors},
    )
    conn.execute(
        "INSERT INTO rfq (id, org_id, number, title, status, unit_id, currency, owner_id, version, "
        "published_at) SELECT rfq_id, %(org)s, 'RFQ' || lpad(i::text, 5, '0'), 'RFQ ' || i, "
        "'awarded', %(bu)s, 'USD', %(admin)s, 1, now() FROM seed_rfq",
        args,
    )
    conn.execute(
        "INSERT INTO rfq_version (org_id, rfq_id, version, snapshot, diff, published_by) "
        "SELECT %(org)s, rfq_id, 1, '{}', '{}', %(admin)s FROM seed_rfq",
        args,
    )
    conn.execute(
        "INSERT INTO rfq_invitee (org_id, rfq_id, vendor_id, contact_ids, vendor_snapshot, "
        "invited_by) SELECT %(org)s, rfq_id, vendor_id, ARRAY[gen_random_uuid()], '{}', %(admin)s "
        "FROM seed_rfq",
        args,
    )
    conn.execute(
        "INSERT INTO rfq_line (id, org_id, rfq_id, line_no, requisition_id, requisition_line_id, "
        "requisition_version, quantity, description, uom_code, currency) "
        "SELECT line_id, %(org)s, rfq_id, 1, req_id, req_line_id, 1, 10, 'Seeded line', 'EA', "
        "'USD' "
        "FROM seed_rfq",
        args,
    )
    # A submitted bid is immutable, so: draft, its line, then submit with the evidence attached.
    conn.execute(
        "INSERT INTO bid (id, org_id, rfq_id, vendor_id, rfq_version, currency, sent_at, "
        "keyed_by) SELECT bid_id, %(org)s, rfq_id, vendor_id, 1, 'USD', now(), %(admin)s "
        "FROM seed_rfq",
        args,
    )
    conn.execute(
        "INSERT INTO bid_line (org_id, bid_id, rfq_line_id, quantity, quoted, unit_price, "
        "line_total) SELECT %(org)s, bid_id, line_id, 10, true, 90, 900 FROM seed_rfq",
        args,
    )
    conn.execute(
        "UPDATE bid SET status = 'submitted', submitted_at = now(), evidence_attachment_id = "
        "s.att_id FROM seed_rfq s WHERE bid.id = s.bid_id",
    )
    conn.execute(
        "INSERT INTO award (id, org_id, number, rfq_id, basis, status, rates, created_by, "
        "approved_at) SELECT award_id, %(org)s, 'AWD' || lpad(i::text, 5, '0'), rfq_id, "
        "'lowest_cost_supplier', 'approved', '{}', %(admin)s, now() FROM seed_rfq",
        args,
    )
    conn.execute(
        "INSERT INTO award_line (org_id, award_id, rfq_line_id, vendor_id, bid_id, quantity, "
        "unit_price, currency, amount_vendor, amount_rfq, ordered_qty) "
        "SELECT %(org)s, award_id, line_id, vendor_id, bid_id, 10, 90, 'USD', 900, 900, 10 "
        "FROM seed_rfq",
        args,
    )
    conn.execute(
        "INSERT INTO purchase_order (id, org_id, number, unit_id, vendor_id, requisition_id, "
        "vendor_snapshot, award_id, currency, rate, bill_to, recipients, requester_id, status, "
        "created_by, requisition_version) "
        "SELECT gen_random_uuid(), %(org)s, 'PO' || lpad(g::text, 5, '0'), %(bu)s, s.vendor_id, "
        "r.id, jsonb_build_object('trading_name', v.trading_name, 'legal_name', v.legal_name, "
        "'eligibility', jsonb_build_object('eligible', true)), s.award_id, 'USD', "
        "jsonb_build_object('rate', '1', 'to', 'USD'), '{}', '[]', %(admin)s, 'draft', "
        "%(admin)s, 1 "
        "FROM generate_series(1, %(pos)s) g "
        "JOIN seed_rfq s ON s.i = ((g - 1) %% %(rfqs)s) + 1 "
        "JOIN vendor v ON v.id = s.vendor_id "
        "JOIN (SELECT id, row_number() OVER (ORDER BY number) AS rn FROM requisition "
        "      WHERE org_id = %(org)s) r ON r.rn = g",
        args | {"pos": p.pos, "rfqs": p.rfqs},
    )
    conn.execute(
        "INSERT INTO po_line (org_id, po_id, line_no, award_id, rfq_line_id, vendor_id, "
        "requisition_id, requisition_line_id, description, uom_code, quantity, unit_price, "
        "project_id, price, tax, freight, line_total, budget_amount, budget_amount_project) "
        "SELECT po.org_id, po.id, 1, po.award_id, s.line_id, po.vendor_id, po.requisition_id, "
        "l.id, 'Seeded line', 'EA', 10, 90, r.project_id, 900, 0, 0, 900, 900, 900 "
        "FROM purchase_order po JOIN seed_rfq s ON s.award_id = po.award_id "
        "JOIN requisition r ON r.id = po.requisition_id "
        "JOIN requisition_line l ON l.requisition_id = r.id WHERE po.org_id = %(org)s",
        args,
    )
    conn.execute(  # an issued order's lines are immutable: issue it last
        "UPDATE purchase_order SET status = 'issued', issued_at = now(), issued_by = %(admin)s "
        "WHERE org_id = %(org)s",
        args,
    )
    # Numbering: advance every counter past what was written, so a created document cannot
    # collide with a seeded number (project numbers carry the year, the others do not).
    conn.execute(
        "INSERT INTO numbering_counter (org_id, scope_id, doc_type, year, last_value) VALUES "
        "(%(org)s, %(bu)s, 'project', %(year)s, %(projects)s), "
        "(%(org)s, %(bu)s, 'requisition', 0, %(reqs)s), (%(org)s, %(bu)s, 'rfq', 0, %(rfqs)s), "
        "(%(org)s, %(bu)s, 'award', 0, %(rfqs)s), (%(org)s, %(bu)s, 'po', 0, %(pos)s), "
        "(%(org)s, %(org)s, 'vendor', 0, %(vendors)s)",
        args
        | {
            "projects": p.projects,
            "reqs": p.requisitions,
            "rfqs": p.rfqs,
            "pos": p.pos,
            "vendors": p.vendors,
        },
    )


def seed(
    conn: Conn, settings: Settings, *, scale: float = 1.0, users: int = USERS
) -> dict[str, object]:
    """Seed an EMPTY database (autocommit connection). Returns the large organization's ids."""
    if reason := refuse_reason(
        settings.database_url.get_secret_value() if settings.database_url else None
    ):
        raise RefusedHost(reason)
    if _first(conn, "SELECT count(*) FROM organization") != 0:
        raise RuntimeError("refused: the database is not empty; reset it first")
    register_document_types()  # workflow validation needs every adapter; health.py does it in prod
    hasher = build_argon2_hasher(settings)
    password_hash = hasher.hash(PASSWORD)  # once: every seeded person shares one local password
    result: dict[str, object] = {}
    with correlation_context(str(uuid4())):
        for index, p in enumerate(plans(scale)):
            org_id = asyncio.run(
                bootstrap(
                    conn,
                    org_name=f"Perf organization {index}",
                    org_code=p.code,
                    admin_email=admin_email(p.code),
                    password_hash=password_hash,
                    settings=settings,
                    base_currency="USD",
                )
            ).org_id
            scope = Scope(org_id)
            admin = cast(
                UUID,
                _first(conn, "SELECT id FROM identity WHERE email = %s", (admin_email(p.code),)),
            )
            org = OrgService(conn, scope, admin)
            unit = org.create_unit(OrgUnitCreate(code="PERF-OPS", name="Operations", kind="bu"))
            org.create_address(
                unit.id,
                OrgAddressCreate(
                    kind="ship_to",
                    line1="1 Harbor Road",
                    city="Springfield",
                    country="US",
                    effective_from=START,
                ),
            )
            for kind, code, name, attributes in (
                ("department", "OPS", "Operations", {}),
                ("ledger_account", "6100", "Maintenance spares", {"account_type": "expense"}),
            ):
                org.create_master(
                    kind,
                    MasterCreate(code=code, name=name, attributes=attributes, effective_from=START),
                )
            with conn.transaction():
                _bulk(conn, org_id, unit.id, admin, p)
            if index == 0:
                result = {"org_id": org_id, "unit_id": unit.id, "admin": admin, "code": p.code}
                result["users"] = _large_org_users(
                    conn, settings, scope, org_id, admin, password_hash, users
                )
                # The Free plan caps projects at 500, users at 25, storage at 1 GB: lift all three
                # above the seeded volumes plus the 10,000-row import.
                set_limit(conn, p.code, "projects", p.projects + IMPORT_ROWS * 2)
                set_limit(conn, p.code, "users", users * 4)
                set_limit(conn, p.code, "storage", p.attachments * ATTACHMENT_BYTES * 4)
        conn.execute("ANALYZE")
        for org_id in cast(list[UUID], [r[0] for r in conn.execute("SELECT id FROM organization")]):
            scope = Scope(org_id)
            reconcile_org(conn, scope)
            assert refresh_org(conn, scope) in ("refreshed", "skipped")
    _assert_consistent(conn)
    return result


def _large_org_users(
    conn: Conn,
    settings: Settings,
    scope: Scope,
    org_id: UUID,
    admin: UUID,
    password_hash: str,
    count: int,
) -> list[UUID]:
    """40 administrators holding every permission, and the requisition workflow they approve."""
    provider = asyncio.run(build_local_identity_provider(cast(IdentityConnection, conn), settings))
    ids: list[UUID] = []
    if settings.mfa_encryption_key is None:
        raise RuntimeError("MFA_ENCRYPTION_KEY is required: the seeded users are TOTP enrolled")
    cipher = SecretCipher.from_urlsafe_base64(settings.mfa_encryption_key.get_secret_value())
    with tenant_transaction(cast(RlsSession, conn), scope):
        access = IdentityAuthorizationService(
            cast(IdentityAuthorizationConnection, conn), scope, IdentityId(admin)
        )
        role_id = cast(
            UUID,
            _first(
                conn,
                "SELECT id FROM role WHERE org_id = %s AND code = 'organization-administrator'",
                (org_id,),
            ),
        )
        for number in range(1, count + 1):
            identity = provider.create_identity_with_hash(user_email(number), password_hash)
            add_identity_membership(cast(IdentityAuthorizationConnection, conn), identity, org_id)
            access.grant_role(identity, role_id, AuthorizationTarget(ScopeType.ORG, org_id))
            ids.append(cast(UUID, identity))
            # Enrolled, as an administrator must be: sign-in then asks for the known code.
            conn.execute(
                "INSERT INTO mfa_factor (identity_id, secret_ciphertext, active_recovery_set_id, "
                "activated_at, updated_at) VALUES (%s, %s, gen_random_uuid(), now(), now())",
                (identity, cipher.encrypt(identity, totp_secret(number))),
            )
    workflows = WorkflowService(conn, scope, admin)
    definition = workflows.create(
        WorkflowCreate(
            document_type="requisition",
            name="Perf requisition",
            scope_type="org",
        )
    )
    workflows.create_version(
        definition.id,
        WorkflowVersionWrite(
            graph={  # type: ignore[arg-type]
                "nodes": [
                    {"id": "start", "kind": "start"},
                    {
                        "id": "one",
                        "kind": "approval",
                        "name": "Approval",
                        "approvers": {"type": "users", "user_ids": [str(i) for i in ids]},
                        "mode": "any",
                    },
                    {"id": "end", "kind": "end"},
                ],
                "edges": [{"from": "start", "to": "one"}, {"from": "one", "to": "end"}],
            }
        ),
    )
    workflows.publish(definition.id, 1, True)
    return ids


def _assert_consistent(conn: Conn) -> None:
    """Balances equal their ledger, and every reporting summary is current (else figures lie)."""
    drift = _first(
        conn,
        "SELECT count(*) FROM project_balance b JOIN (SELECT project_id, "
        "SUM(amount) FILTER (WHERE bucket='allocated') a, "
        "SUM(amount) FILTER (WHERE bucket='reserved') r, "
        "SUM(amount) FILTER (WHERE bucket='committed') c, "
        "SUM(amount) FILTER (WHERE bucket='actual') x "
        "FROM ledger_entry GROUP BY project_id) t ON t.project_id = b.project_id "
        "WHERE (b.allocated, b.reserved, b.committed, b.actual) IS DISTINCT FROM "
        "(COALESCE(t.a,0), COALESCE(t.r,0), COALESCE(t.c,0), COALESCE(t.x,0))",
    )
    assert drift == 0, f"{drift} project balances differ from the ledger"
    stale = _first(
        conn,
        "SELECT count(*) FROM organization o WHERE NOT EXISTS (SELECT 1 FROM "
        "reporting_summary_state s WHERE s.org_id = o.id AND s.as_of IS NOT NULL)",
    )
    assert stale == 0, f"{stale} organizations have no current reporting summary"


def main(argv: Sequence[str] | None = None, env: Mapping[str, str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scale", type=float, default=1.0)
    args = parser.parse_args(argv)
    # Before Settings(): the refusal must not depend on a valid or complete configuration.
    reason = refuse_reason((env if env is not None else os.environ).get("DATABASE_URL"))
    if reason is not None:
        print(reason, file=sys.stderr)
        return 2
    settings = Settings()
    assert settings.database_url is not None
    with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as conn:
        result = seed(conn, settings, scale=args.scale)
    print(f"seeded {ORGS} organizations at scale {args.scale}; large organization {result['code']}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
