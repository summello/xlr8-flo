"""Operator CLI: create the demo tenant, synthetic and marked non-production (E18-S09, TEN-011).

    python -m flo.modules.org.demo create [--org-code DEMO]

Composes the existing services, as `walkthrough_seed` does, but it is meant to run against a remote
database: the guards are the `is_demo` flag and the refusal to touch an existing organization code.
It lives here and not in `modules/org` because only the composition root may import every module.
"""

from __future__ import annotations

import argparse
import asyncio
import getpass
import hashlib
import os
import sys
from collections.abc import Sequence
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Literal, cast
from uuid import UUID, uuid4

import psycopg
from pydantic import JsonValue

from flo.api.document_types import register_document_types
from flo.kernel.audit import ActorKind, AuditActor, AuditWriter, Outcome
from flo.kernel.audit.writer import AuditConnection
from flo.kernel.config import Settings
from flo.kernel.identity import (
    IdentityConnection,
    IdentityId,
    PasswordPolicyError,
    build_local_identity_provider,
)
from flo.kernel.logging import correlation_context
from flo.kernel.multipart import MultipartUpload
from flo.kernel.ports.storage import Storage
from flo.kernel.storage import create_storage
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.approvals.schemas import (
    DecisionWrite,
    WorkflowCreate,
    WorkflowGraph,
    WorkflowVersionWrite,
)
from flo.modules.approvals.service import WorkflowService, active_instance, decide, start
from flo.modules.assets.schemas import AssetCreate
from flo.modules.assets.service import AssetService
from flo.modules.budget.reconcile import reconcile_org
from flo.modules.budget.schemas import BalanceRead
from flo.modules.budget.service import get_balance
from flo.modules.collaboration.service import CollaborationService
from flo.modules.identity.service import (
    AuthorizationConnection,
    AuthorizationResolver,
    AuthorizationTarget,
    IdentityAuthorizationConnection,
    IdentityAuthorizationService,
    ScopeType,
    add_identity_membership,
)
from flo.modules.org import demo_data as data
from flo.modules.org.bootstrap import BootstrapConflict, bootstrap
from flo.modules.org.schemas import MasterCreate, OrgAddressCreate, OrgUnitCreate
from flo.modules.org.service import OrgService
from flo.modules.projects.schemas import BudgetRequest, ProjectCreate, TransitionCreate
from flo.modules.projects.service import ProjectService
from flo.modules.purchasing.issue import issue
from flo.modules.purchasing.schemas import PoCreate, PoLineIn
from flo.modules.purchasing.service import PurchaseOrderService
from flo.modules.requisitions.lines import LineService
from flo.modules.requisitions.schemas import (
    LineCreate,
    RequisitionCreate,
    RequisitionTransitionCreate,
)
from flo.modules.requisitions.service import CatalogueService, RequisitionService
from flo.modules.sourcing.awards import (
    AwardCreate,
    AwardLineIn,
    AwardLinesPut,
    AwardPatch,
    AwardService,
)
from flo.modules.sourcing.bids import BidService
from flo.modules.sourcing.lifecycle import RfqLifecycle, close_due
from flo.modules.sourcing.schemas import (
    BidCreate,
    BidLineIn,
    BidPatch,
    BidSubmit,
    InviteeCreate,
    RfqContentPatch,
    RfqCreate,
    RfqLineIn,
)
from flo.modules.vendors.schemas import ChangeCreate, ContactCreate, SubmitCreate, VendorCreate
from flo.modules.vendors.service import VendorService

Connection = psycopg.Connection[tuple[object, ...]]
START = date(2020, 1, 1)


class AlreadySeeded(Exception):
    """The organization code is taken; the seed never edits an existing tenant."""


class SeedCheckFailed(Exception):
    """The seeded tenant does not reconcile; it is partial and unusable."""


def emails(code: str) -> dict[str, str]:
    """Reserved-domain addresses (RFC 2606). A non-default code gets its own, so a rerun after a
    failed seed does not collide with the identities of the partial tenant."""
    suffix = "" if code == data.DEFAULT_CODE else f".{code.lower()}"
    locals_ = {"admin": data.ADMIN_LOCAL} | {key: local for key, local, _ in data.PEOPLE}
    return {key: f"{local}{suffix}@example.com" for key, local in locals_.items()}


class _Seed:
    """The ids one run collects. Each call names the person whose role would do it."""

    def __init__(
        self, conn: Connection, settings: Settings, storage: Storage, org_id: UUID
    ) -> None:
        self.conn, self.settings, self.storage = conn, settings, storage
        self.scope = Scope(org_id)
        self.people: dict[str, UUID] = {}
        self.units: list[UUID] = []
        self.ship_to: list[UUID] = []
        self.projects: list[UUID] = []
        self.vendors: list[UUID] = []
        self.requisitions: dict[str, UUID] = {}
        self.purchase_orders: list[UUID] = []

    def approve(
        self,
        kind: str,
        document_id: UUID,
        who: str,
        version: int = 1,
        outcome: Literal["approve", "reject", "return"] = "approve",
    ) -> None:
        instance = active_instance(self.conn, self.scope, kind, document_id)
        assert instance is not None
        decide(
            self.conn,
            self.scope,
            task_id=instance.tasks[-1].id,
            actor_id=self.people[who],
            body=DecisionWrite(
                outcome=outcome,
                document_version=version,
                comment=None if outcome == "approve" else "Please revise before this goes ahead.",
                reject_mode="permanent" if outcome == "reject" else None,
            ),
        )

    # -- organization, master data, people, workflows ------------------------------------------

    def organization(self) -> None:
        org = OrgService(self.conn, self.scope, self.people["admin"])
        for code, name, street in data.UNITS:
            unit = org.create_unit(OrgUnitCreate(code=code, name=name, kind="bu"))
            self.units.append(unit.id)
            kinds: tuple[Literal["bill_to", "ship_to"], ...] = ("bill_to", "ship_to")
            for kind in kinds:
                address = org.create_address(
                    unit.id,
                    OrgAddressCreate(
                        kind=kind,
                        line1=street,
                        city="Springfield",
                        country="US",
                        effective_from=START,
                    ),
                )
                if kind == "ship_to":
                    self.ship_to.append(address.id)
        rows: list[tuple[str, str, str, dict[str, JsonValue]]] = [
            ("department", code, name, {}) for code, name in data.DEPARTMENTS
        ]
        rows += [
            ("ledger_account", code, name, {"account_type": "expense"})
            for code, name in data.LEDGER_ACCOUNTS
        ]
        for kind_, code, name, attributes in rows:
            org.create_master(
                kind_,
                MasterCreate(code=code, name=name, attributes=attributes, effective_from=START),
            )

    async def create_people(self, password: str, addresses: dict[str, str]) -> None:
        provider = await build_local_identity_provider(
            cast(IdentityConnection, self.conn), self.settings
        )
        conn = cast(IdentityAuthorizationConnection, self.conn)
        with tenant_transaction(cast(RlsSession, self.conn), self.scope):
            access = IdentityAuthorizationService(
                conn, self.scope, IdentityId(self.people["admin"])
            )
            for key, _, roles in data.PEOPLE:
                identity = await provider.create_identity(addresses[key], password)
                add_identity_membership(conn, identity, self.scope.org_id)
                self.people[key] = cast(UUID, identity)
                for role in roles:
                    row = self.conn.execute(
                        "SELECT id FROM role WHERE org_id = %s AND code = %s",
                        (self.scope.org_id, role),
                    ).fetchone()
                    assert row is not None
                    access.grant_role(
                        identity,
                        cast(UUID, row[0]),
                        AuthorizationTarget(ScopeType.BU, self.units[0]),
                    )

    def workflows(self) -> None:
        """Published only after the grants exist: publish checks each approver against them."""
        service = WorkflowService(self.conn, self.scope, self.people["admin"])
        for document_type, who in data.WORKFLOWS.items():
            definition = service.create(
                WorkflowCreate.model_validate(
                    {
                        "document_type": document_type,
                        "name": f"Demo {document_type}",
                        "scope_type": "bu",
                        "scope_id": self.units[0],
                    }
                )
            )
            service.create_version(
                definition.id,
                WorkflowVersionWrite(
                    graph=WorkflowGraph.model_validate(
                        {
                            "nodes": [
                                {"id": "start", "kind": "start"},
                                {
                                    "id": "one",
                                    "kind": "approval",
                                    "name": "Approval",
                                    "approvers": {
                                        "type": "users",
                                        "user_ids": [str(self.people[who])],
                                    },
                                    "mode": "any",
                                },
                                {"id": "end", "kind": "end"},
                            ],
                            "edges": [{"from": "start", "to": "one"}, {"from": "one", "to": "end"}],
                        }
                    )
                ),
            )
            service.publish(definition.id, 1, True)

    # -- vendors and projects ------------------------------------------------------------------

    def create_vendors(self) -> None:
        service = VendorService(self.conn, self.scope, self.people["admin"], self.settings)
        for number, (name, state) in enumerate(data.VENDORS, start=1):
            vendor = service.create(
                VendorCreate(
                    trading_name=name,
                    legal_name=f"{name} LLC",
                    availability="restricted",
                    unit_ids=[self.units[0]],
                )
            )
            self.vendors.append(vendor.id)
            for contact_type in ("billing", "service_delivery"):
                service.create_contact(
                    vendor.id,
                    ContactCreate(
                        type=contact_type,
                        name=f"{name} {contact_type.replace('_', ' ')}",
                        email=f"vendor{number}.{contact_type}@example.com",
                    ),
                )
            change = service.submit(vendor.id, SubmitCreate())
            if state == "pending_approval":
                continue
            self.approve("vendor", change.id, "approver")
            if state == "suspended":
                suspension = service.request_change(
                    vendor.id,
                    ChangeCreate(kind="suspend", reason="Insurance certificate has lapsed."),
                )
                self.approve("vendor", suspension.id, "approver")

    def create_projects(self) -> None:
        service = ProjectService(self.conn, self.scope, self.people["admin"], self.settings)
        for name, amount, unit in data.PROJECTS:
            project = service.create(
                ProjectCreate(
                    bu_id=self.units[unit],
                    name=name,
                    department_code=data.DEPARTMENTS[0][0],
                    ledger_account_code=data.LEDGER_ACCOUNTS[0][0],
                    currency="USD",
                    budget=BudgetRequest(amount=Decimal(amount), currency="USD"),
                    sponsor_ids=[self.people["admin"]] if unit == 0 else [],
                )
            )
            self.projects.append(project.id)
            if unit != 0:
                continue  # stays a draft budget request
            with tenant_transaction(cast(RlsSession, self.conn), self.scope):
                service.transition(
                    project.id,
                    TransitionCreate(to="approval_pending"),
                    str(service.get(project.id).version),
                    lambda _: True,
                )
                start(  # as the route does: the service only moves the status
                    self.conn,
                    self.scope,
                    document_type="project",
                    document_id=project.id,
                    actor_id=self.people["admin"],
                    resolver=AuthorizationResolver(
                        cast(AuthorizationConnection, self.conn), self.scope
                    ),
                )
            self.approve("project", project.id, "approver", service.get(project.id).version)

    # -- requisitions --------------------------------------------------------------------------

    def _requisitions(self) -> RequisitionService:
        return RequisitionService(self.conn, self.scope, self.people["requester"], self.settings)

    def requisition(self, key: str, submit: bool) -> None:
        title, project, quantity, price, typed = data.REQUISITIONS[key]
        service = self._requisitions()
        row = service.create(
            RequisitionCreate(
                title=title,
                project_id=self.projects[project],
                justification=f"Needed for {title.lower()}.",
                needed_by=datetime.now(UTC).date() + timedelta(days=45),
                delivery_address_id=self.ship_to[0],
            )
        )
        if typed is None:
            source = data.REQUISITIONS[data.CATALOGUE_FROM[key]][4]
            assert source is not None
            found = CatalogueService(self.conn, self.scope).search(self.units[0], source, "item", 5)
            line = LineCreate(
                catalogue_item_id=found.rows[0].id, quantity=quantity, unit_price=price
            )
        else:
            line = LineCreate(
                line_type="item",
                description=typed,
                uom_code="EA",
                quantity=quantity,
                unit_price=price,
            )
        LineService(self.conn, self.scope, self.people["requester"], self.settings).write(
            row.id, str(row.version), body=line
        )
        self.requisitions[key] = row.id
        if submit:
            service.transition(
                row.id,
                RequisitionTransitionCreate(to="approval_pending"),
                str(service.get(row.id).version),
                lambda _: True,
                lambda _: True,
            )

    def create_requisitions(self) -> None:
        # R4 and R6 first: submitting them is what creates their catalogue items.
        self.requisition("R4", submit=True)
        self.requisition("R6", submit=True)
        for key, submit in (
            ("R1", False),
            ("R2", False),
            ("R3", True),
            ("R5", True),
            ("R7", True),
            ("R8", True),
        ):
            self.requisition(key, submit)
        service = self._requisitions()
        outcomes: tuple[tuple[str, Literal["approve", "return"]], ...] = (
            ("R5", "approve"),
            ("R6", "approve"),
            ("R7", "return"),
        )
        for key, outcome in outcomes:
            id = self.requisitions[key]
            self.approve("requisition", id, "approver", service.get(id).version, outcome)
        rejected = self.requisitions["R8"]
        self.approve("requisition", rejected, "approver", service.get(rejected).version, "reject")

    # -- sourcing and purchasing ---------------------------------------------------------------

    def rfq(self, key: str, quantity: str, vendors: Sequence[int], title: str) -> tuple[UUID, UUID]:
        """A published RFQ on the requisition's one line; returns (rfq id, rfq line id)."""
        buyer = self.people["buyer"]
        requisition = self._requisitions().get(self.requisitions[key])
        line = LineService(self.conn, self.scope, buyer, self.settings).list_lines(requisition.id)
        rfqs = RfqLifecycle(self.conn, self.scope, buyer, self.settings)
        rfq = rfqs.create(
            RfqCreate(
                title=title,
                lines=[
                    RfqLineIn(
                        requisition_line_id=line.rows[0].id,
                        requisition_version=requisition.version,
                        quantity=quantity,
                    )
                ],
            )
        )
        rfqs.update_content(
            rfq.id,
            RfqContentPatch(
                specifications=f"Supply and deliver: {title.lower()}.",
                delivery_location="Headquarters goods-in",
                delivery_terms="Delivered to site",
                terms="Payment 30 days from invoice.",
                deadline_at=datetime.now(UTC) + timedelta(days=14),
            ),
            str(rfq.edit_revision),
        )
        for index in vendors:
            rfqs.add_invitee(rfq.id, InviteeCreate(vendor_id=self.vendors[index]), False)
        published = rfqs.publish(rfq.id, notify=False)  # the seed never emails a vendor
        return published.id, published.lines[0].id

    def award(self) -> tuple[UUID, UUID]:
        """Three bids, the lowest awarded all six units; returns (award id, rfq line id)."""
        buyer = self.people["buyer"]
        rfq_id, line_id = self.rfq("R5", "6", [i for _, i in data.AWARDED_BIDS], "Cooling pumps")
        bids = BidService(self.conn, self.scope, buyer, self.settings)
        files = CollaborationService(self.conn, self.scope, buyer, self.storage)
        for price, index in data.AWARDED_BIDS:
            bid = bids.capture(
                rfq_id,
                BidCreate(
                    vendor_id=self.vendors[index],
                    rfq_version=1,
                    currency="USD",
                    sent_at=datetime.now(UTC),
                ),
            )
            quote = f"Demo quotation: {data.VENDORS[index][0]}, unit price USD {price}.\n".encode()
            evidence = files.store_demo_evidence(
                "bid",
                bid.id,
                MultipartUpload(
                    "quotation.txt", "text/plain", quote, hashlib.sha256(quote).hexdigest(), {}
                ),
            )
            bid = bids.patch(
                rfq_id,
                bid.id,
                BidPatch(
                    lines=[
                        BidLineIn(
                            rfq_line_id=line_id,
                            quoted=True,
                            unit_price=price,
                            tax="0",
                        )
                    ],
                    evidence_attachment_id=evidence.id,
                ),
                str(bid.row_version),
            )
            bids.submit(rfq_id, bid.id, BidSubmit(), str(bid.row_version))
        RfqLifecycle(self.conn, self.scope, buyer, self.settings).end_bidding(rfq_id)
        close_due(self.conn, self.scope)
        RfqLifecycle(self.conn, self.scope, buyer, self.settings).start_evaluation(rfq_id)
        awards = AwardService(self.conn, self.scope, buyer, self.settings)
        award = awards.draft(rfq_id, AwardCreate(basis="manual"))
        award = awards.put_lines(
            rfq_id,
            AwardLinesPut(
                lines=[
                    AwardLineIn(
                        rfq_line_id=line_id,
                        vendor_id=self.vendors[data.AWARDED_BIDS[0][1]],
                        quantity="6",
                    )
                ]
            ),
            str(award.version),
        )
        award = awards.patch(
            rfq_id, AwardPatch(rationale="Lowest landed cost."), str(award.version)
        )
        award = awards.submit(rfq_id)
        self.approve("award", award.id, "sourcing_approver", award.version)
        return award.id, line_id

    def create_orders(self, award_id: UUID, line_id: UUID) -> None:
        buyer = self.people["buyer"]
        service = PurchaseOrderService(self.conn, self.scope, buyer, self.settings)
        for quantity, state in (("1", "draft"), ("1", "approved"), ("2", "issued")):
            order = service.create(
                PoCreate(
                    award_id=award_id,
                    vendor_id=self.vendors[data.AWARDED_BIDS[0][1]],
                    lines=[PoLineIn(rfq_line_id=line_id, quantity=quantity)],
                )
            )
            self.purchase_orders.append(order.id)
            if state == "draft":
                continue
            order = service.submit(order.id)
            self.approve("po", order.id, "po_approver", order.version)
            if state == "issued":
                issue(
                    self.conn,
                    self.scope,
                    order.id,
                    buyer,
                    str(service.get(order.id).version),
                    settings=self.settings,
                    send_email=False,  # the seed never emails a vendor
                )

    def create_assets(self) -> None:
        service = AssetService(self.conn, self.scope, self.people["admin"], self.settings)
        for description in ("Forklift truck", "Air compressor"):
            service.create(AssetCreate(unit_id=self.units[0], description=description))

    # -- proof ---------------------------------------------------------------------------------

    def check(self) -> None:
        """P6: the books reconcile and no project is overspent, or the tenant is not finished."""
        run_id = reconcile_org(self.conn, self.scope)
        with tenant_transaction(cast(RlsSession, self.conn), self.scope):
            row = self.conn.execute(
                "SELECT status FROM reconcile_run WHERE org_id = %s AND id = %s",
                (self.scope.org_id, run_id),
            ).fetchone()
        if row is None or row[0] != "ok":
            raise SeedCheckFailed
        for project_id in self.projects:
            balance: BalanceRead = get_balance(self.conn, self.scope, project_id)
            if balance.available < 0:
                raise SeedCheckFailed

    def record(self, code: str) -> None:
        with tenant_transaction(cast(RlsSession, self.conn), self.scope):
            AuditWriter(cast(AuditConnection, self.conn), self.scope).write(
                actor=AuditActor(ActorKind.SYSTEM),
                action="org.demo_seeded",
                target_type="organization",
                target_id=self.scope.org_id,
                outcome=Outcome.SUCCESS,
                after_source={
                    "code": code,
                    "projects": len(self.projects),
                    "requisitions": len(self.requisitions),
                    "purchase_orders": len(self.purchase_orders),
                },
                after_fields=("code", "projects", "requisitions", "purchase_orders"),
            )


def seed(
    conn: Connection,
    settings: Settings,
    storage: Storage,
    *,
    password: str,
    org_code: str = data.DEFAULT_CODE,
) -> dict[str, object]:
    """Create the demo tenant; raises AlreadySeeded if the code exists.

    Not one transaction: numbering allocates on its own connection and must see the committed org.
    A failed run leaves a partial organization (still marked demo); rerun with another code.
    """
    code = org_code.upper()
    addresses = emails(code)
    register_document_types()  # workflow validation needs every adapter
    with correlation_context(str(uuid4())):
        result = asyncio.run(
            bootstrap(
                conn,
                org_name=data.ORG_NAME,
                org_code=code,
                admin_email=addresses["admin"],
                password=password,
                settings=settings,
                base_currency="USD",
                is_demo=True,
            )
        )
        if not result.created:  # the code already exists
            raise AlreadySeeded
        run = _Seed(conn, settings, storage, result.org_id)
        admin = conn.execute(
            "SELECT id FROM identity WHERE email = %s", (addresses["admin"],)
        ).fetchone()
        assert admin is not None
        run.people["admin"] = cast(UUID, admin[0])
        run.organization()
        asyncio.run(run.create_people(password, addresses))
        run.workflows()
        run.create_vendors()
        run.create_projects()
        run.create_requisitions()
        run.rfq("R6", "1", [0, 1, 2], "Racking bays")  # published, bids open
        run.create_orders(*run.award())
        run.create_assets()
        run.check()
        run.record(code)
    return {"org_id": result.org_id, "admin_email": addresses["admin"], "code": code}


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("create").add_argument("--org-code", default=data.DEFAULT_CODE)
    try:
        args = parser.parse_args(argv)
    except SystemExit as exc:
        return int(exc.code or 0)
    try:
        settings = Settings()
        if settings.database_url is None:
            print("Configure DATABASE_URL before creating the demo tenant.", file=sys.stderr)
            return 2
        password = os.environ.get("FLO_DEMO_PASSWORD") or getpass.getpass(
            "Password for the demo accounts: "
        )
        storage = create_storage(settings)
        with psycopg.connect(settings.database_url.get_secret_value(), autocommit=True) as conn:
            result = seed(conn, settings, storage, password=password, org_code=args.org_code)
    except PasswordPolicyError:
        print("Password does not meet NIST policy; choose a longer passphrase.", file=sys.stderr)
        return 2
    except AlreadySeeded:
        print("already exists: use another --org-code", file=sys.stderr)
        return 3
    except BootstrapConflict:
        print(
            "already exists: a demo account is already assigned; use another --org-code",
            file=sys.stderr,
        )
        return 3
    except ValueError as exc:
        if "Organization code" in str(exc):
            print(str(exc), file=sys.stderr)
            return 2
        print("Demo creation failed.", file=sys.stderr)
        return 1
    except Exception:
        # SEC-011: no SQL, path or host reaches the operator's terminal or a captured log.
        print("Demo creation failed.", file=sys.stderr)
        return 1
    print(f"Organization: {result['org_id']} (code {result['code']})")
    print(f"Administrator: {result['admin_email']}")
    print("Sign in with the password you supplied, then enroll MFA.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
