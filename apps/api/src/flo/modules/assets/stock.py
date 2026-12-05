"""Stock movements: append-only history, in-transaction balance, guarded outbound stock."""

import base64
import json
from contextlib import AbstractContextManager
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import cast
from uuid import UUID, uuid4

import psycopg
from psycopg import errors

from flo.kernel.audit import ActorKind, AuditActor, Outcome
from flo.kernel.audit.writer import AuditConnection, AuditWriter
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.money import currency_exponent, quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.assets.models import WarehouseRepository
from flo.modules.assets.schemas import (
    ActorRead,
    AssignmentCreate,
    AssignmentPage,
    AssignmentRead,
    CountApprove,
    CountCreate,
    CountPage,
    CountRead,
    CountReject,
    CustodianRead,
    DisposalCreate,
    LineageRow,
    MovementPage,
    MovementRead,
    OriginRead,
    ReceiptCreate,
    ReceiptRead,
    ReturnCreate,
    StockPage,
    StockRow,
    TransferCreate,
    TransferRead,
    WarehouseValuation,
)
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    emails_by_id,
    names_by_id,
    user_exists,
)
from flo.modules.org.service import OrgService
from flo.modules.projects.service import ProjectService
from flo.modules.requisitions.service import CatalogueService
from flo.modules.vendors.schemas import conflict

__all__ = ["StockService"]

type Conn = psycopg.Connection[tuple[object, ...]]
# (origin receipt, its occurred_at, quantity), one entry per origin
type Slice = tuple[UUID, datetime, Decimal]
# (layer id, origin receipt, its occurred_at, quantity remaining)
type Layer = tuple[UUID, UUID, datetime, Decimal]

KINDS = (
    "receipt",
    "transfer_out",
    "transfer_in",
    "assignment",
    "return",
    "adjustment",
    "disposal",
)
MOVEMENT = (
    "SELECT m.id, m.warehouse_id, m.item_id, i.description, i.uom_code, m.location_id, l.code, "
    "m.kind, m.quantity, m.unit_cost, m.currency, m.reason, m.source_type, m.source_id, "
    "m.reference, m.transfer_id, m.actor_id, m.occurred_at, m.value, m.value_currency "
    "FROM stock_movement m "
    "JOIN catalogue_item i ON i.org_id = m.org_id AND i.id = m.item_id "
    "LEFT JOIN warehouse_location l ON l.org_id = m.org_id AND l.id = m.location_id "
)


# CountRead's fields are exactly the columns it reads
COUNT = f"SELECT {', '.join(CountRead.model_fields)} FROM stock_count "


def _invalid(field: str, message: str) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=field, message=message),),
        checks={"problem": "invalid_stock"},
    )


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


def _origin_list(slices: list[Slice]) -> list[dict[str, str]]:
    return [{"origin_receipt_id": str(o), "quantity": str(part)} for o, _, part in slices]


def _outbound_value(value: Decimal, on_hand: Decimal, quantity: Decimal, base: str) -> Decimal:
    """Weighted average (D-28). The last units take what is left, so empty stock holds no value."""
    if quantity == on_hand:
        return value
    with localcontext(prec=50):  # V x q can exceed the default 28 digits
        return quantize(value * quantity / on_hand, base)


def _return_value(
    assigned: Decimal,
    assigned_quantity: Decimal,
    returned: Decimal,
    quantity: Decimal,
    still_out: Decimal,
    base: str,
) -> Decimal:
    """Units come back at the value they left with (T32); the final return takes the remainder."""
    unreturned = assigned - returned
    if quantity == still_out:
        return unreturned
    with localcontext(prec=50):
        share = quantize(assigned * quantity / assigned_quantity, base)
    return min(share, unreturned)  # shares rounded up must never leave the last return negative


def _average(value: Decimal, quantity: Decimal) -> Decimal | None:
    """4 places, half up: shown in the stock list, stored as a gain's unit cost (E14-S07)."""
    if not quantity:
        return None
    with localcontext(prec=50):
        return (value / quantity).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def _cursor(data: dict[str, str]) -> str:
    return base64.urlsafe_b64encode(json.dumps(data).encode()).decode()


def _decode(cursor: str | None, keys: tuple[str, ...]) -> dict[str, str] | None:
    """Keys are validated here: an `id` must be a UUID and an `at` an ISO timestamp."""
    if cursor is None:
        return None
    try:
        decoded = json.loads(base64.urlsafe_b64decode(cursor).decode())
        got = {k: str(decoded[k]) for k in keys}
        if "id" in got:
            UUID(got["id"])
        if "at" in got:
            datetime.fromisoformat(got["at"])
        return got
    except (ValueError, KeyError, TypeError, UnicodeError) as exc:
        raise _invalid("cursor", "Invalid cursor. Restart paging.") from exc


class StockService:
    def __init__(self, connection: Conn, scope: Scope, actor_id: UUID | None = None) -> None:
        self.connection = connection
        self.scope = scope
        self.actor_id = actor_id
        self.repo = WarehouseRepository(connection, scope)

    def _tx(self) -> AbstractContextManager[RlsSession]:
        return tenant_transaction(cast(RlsSession, self.connection), self.scope)

    # ---- shared steps --------------------------------------------------------------------

    def _lock_warehouses(self, ids: list[UUID]) -> dict[UUID, tuple[UUID, bool]]:
        """FOR SHARE in ascending id order: blocks a concurrent deactivation, never a peer."""
        rows = self.repo.execute(
            "SELECT id, unit_id, active FROM warehouse WHERE org_id=%(org_id)s "
            "AND id = ANY(%(ids)s) ORDER BY id FOR SHARE",
            {"ids": ids},
        ).fetchall()
        return {cast(UUID, r[0]): (cast(UUID, r[1]), cast(bool, r[2])) for r in rows}

    def _source(self, warehouse_id: UUID, found: dict[UUID, tuple[UUID, bool]]) -> UUID:
        if warehouse_id not in found:
            raise ProblemError(ErrorCode.NOT_FOUND)
        unit_id, active = found[warehouse_id]
        if not active:
            raise conflict("warehouse_inactive", "This warehouse is inactive.")
        return unit_id

    def _item(self, warehouse_id: UUID, unit_id: UUID, item_id: UUID) -> tuple[str, str]:
        """(uom_code, description) of a stockable item this warehouse takes."""
        item = CatalogueService(self.connection, self.scope).item(item_id, unit_id)
        if item is None:
            raise _invalid("item_id", "Choose a catalogue item available to this warehouse's unit.")
        if item.line_type != "item":
            raise _invalid("item_id", "Services are not stocked.")
        categories = {
            cast(str, r[0])
            for r in self.repo.execute(
                "SELECT category_code FROM warehouse_category "
                "WHERE org_id=%(org_id)s AND warehouse_id=%(w)s",
                {"w": warehouse_id},
            ).fetchall()
        }
        if categories and item.category_code not in categories:
            raise _invalid(
                "item_id",
                f"This warehouse does not take {item.category_code or 'uncategorised'} items.",
            )
        return item.uom_code, item.description

    def _location(self, warehouse_id: UUID, location_id: UUID | None, field: str) -> None:
        if location_id is None:
            return
        row = self.repo.execute(
            "SELECT 1 FROM warehouse_location WHERE org_id=%(org_id)s AND id=%(id)s "
            "AND warehouse_id=%(w)s AND active",
            {"id": location_id, "w": warehouse_id},
        ).fetchone()
        if row is None:
            raise _invalid(field, "Choose an active location of this warehouse.")

    @staticmethod
    def _quantity(quantity: Decimal, field: str = "quantity") -> None:
        exponent = cast(int, quantity.as_tuple().exponent)
        if exponent < -4:
            raise _invalid(field, "Use at most 4 decimal places.")

    def _base(self, detail: str) -> str:
        base = OrgService(self.connection, self.scope).base_currency()
        if base is None:
            raise conflict("base_currency_unset", detail)
        return base

    def _balance(self, warehouse_id: UUID, item_id: UUID) -> tuple[Decimal, Decimal]:
        """Upsert then lock the balance row (lock before validate); (on hand, its value)."""
        params = {"w": warehouse_id, "i": item_id}
        self.repo.execute(
            "INSERT INTO stock_balance (org_id, warehouse_id, item_id, quantity) "
            "VALUES (%(org_id)s, %(w)s, %(i)s, 0) ON CONFLICT DO NOTHING",
            params,
        )
        row = self.repo.execute(
            "SELECT quantity, value FROM stock_balance WHERE org_id=%(org_id)s "
            "AND warehouse_id=%(w)s AND item_id=%(i)s FOR UPDATE",
            params,
        ).fetchone()
        assert row is not None
        return cast(Decimal, row[0]), cast(Decimal, row[1])

    def _outbound(
        self, warehouse_id: UUID, item_id: UUID, uom: str, quantity: Decimal
    ) -> tuple[Decimal, str]:
        """Refuse more than on hand; (value leaving at the average, currency). Unsigned."""
        on_hand, value = self._balance(warehouse_id, item_id)  # the lock comes first
        if on_hand < quantity:
            raise conflict("insufficient_stock", f"Only {_plain(on_hand)} {uom} on hand.")
        base = self._base("Set the organization's base currency before moving stock.")
        return _outbound_value(value, on_hand, quantity, base), base

    def _move(
        self,
        warehouse_id: UUID,
        item_id: UUID,
        kind: str,
        signed: Decimal,
        body: ReceiptCreate
        | DisposalCreate
        | TransferCreate
        | AssignmentCreate
        | ReturnCreate
        | CountCreate
        | CountRead,
        *,
        value: Decimal,
        value_currency: str,
        location_id: UUID | None,
        unit_cost: Decimal | None = None,
        currency: str | None = None,
        transfer_id: UUID | None = None,
        source_id: UUID | None = None,
        movement_id: UUID | None = None,
        source_type: str | None = None,
    ) -> UUID:
        movement_id = movement_id or uuid4()
        params: dict[str, object] = {
            "id": movement_id,
            "w": warehouse_id,
            "i": item_id,
            "loc": location_id,
            "kind": kind,
            "q": signed,
            "cost": unit_cost,
            "cur": currency,
            "v": value,
            "vcur": value_currency,
            "reason": body.reason,
            "st": source_type or ("manual" if source_id is None else "movement"),
            "sid": source_id,
            "ref": body.reference,
            "t": transfer_id,
            "actor": self.actor_id,
        }
        try:
            self.repo.execute(
                "INSERT INTO stock_movement (id, org_id, warehouse_id, item_id, location_id, "
                "kind, quantity, unit_cost, currency, value, value_currency, reason, "
                "source_type, source_id, reference, transfer_id, actor_id) VALUES (%(id)s, "
                "%(org_id)s, %(w)s, %(i)s, %(loc)s, %(kind)s, %(q)s, %(cost)s, %(cur)s, %(v)s, "
                "%(vcur)s, %(reason)s, %(st)s, %(sid)s, %(ref)s, %(t)s, %(actor)s)",
                params,
            )
            self.repo.execute(
                "UPDATE stock_balance SET quantity = quantity + %(q)s, value = value + %(v)s, "
                "currency = %(vcur)s, updated_at=now() "
                "WHERE org_id=%(org_id)s AND warehouse_id=%(w)s AND item_id=%(i)s",
                params,
            )
        except errors.NumericValueOutOfRange:  # a sum or a value overflows NUMERIC(18,4)
            raise _invalid(
                "quantity", "The quantity or value on hand would be too large."
            ) from None
        return movement_id

    # ---- FIFO layers ---------------------------------------------------------------------
    # Quantity and origin only, never value. Call only while holding the stock_balance lock.

    def _lineage(self, movement_id: UUID, origin_id: UUID, quantity: Decimal) -> None:
        self.repo.execute(
            "INSERT INTO stock_movement_layer (org_id, movement_id, origin_receipt_id, quantity) "
            "VALUES (%(org_id)s, %(m)s, %(o)s, %(q)s)",
            {"m": movement_id, "o": origin_id, "q": quantity},
        )

    def _open_layers(self, warehouse_id: UUID, item_id: UUID) -> list[Layer]:
        """The item's open layers here, oldest first, locked."""
        # ponytail: reads every open layer of the item; page it if one item holds thousands
        return cast(
            list[Layer],
            self.repo.execute(
                "SELECT id, origin_receipt_id, received_at, quantity_remaining FROM stock_layer "
                "WHERE org_id=%(org_id)s AND warehouse_id=%(w)s AND item_id=%(i)s "
                "AND quantity_remaining > 0 ORDER BY received_at, id FOR UPDATE",
                {"w": warehouse_id, "i": item_id},
            ).fetchall(),
        )

    @staticmethod
    def _plan(
        layers: list[Layer], quantity: Decimal, wanted: dict[UUID, Decimal] | None = None
    ) -> list[tuple[UUID, Slice]]:
        """Which layers give how much: oldest first, or only the `wanted` quantity per origin."""
        want = None if wanted is None else dict(wanted)
        picks: list[tuple[UUID, Slice]] = []
        left = quantity
        for layer_id, origin, received_at, remaining in layers:
            part = min(left, remaining)
            if want is not None:
                part = min(part, want.get(origin, Decimal(0)))
            if not part:
                continue
            if want is not None:
                want[origin] -= part
            left -= part
            picks.append((layer_id, (origin, received_at, part)))
        if left:  # the balance and the named origins were already checked: layers have diverged
            raise RuntimeError("stock layers do not cover the balance")
        return picks

    @staticmethod
    def _by_origin(picks: list[tuple[UUID, Slice]]) -> list[Slice]:
        taken: dict[UUID, Slice] = {}
        for _, (origin, received_at, part) in picks:
            before = taken[origin][2] if origin in taken else Decimal(0)
            taken[origin] = (origin, received_at, before + part)
        return list(taken.values())

    def _consume(
        self,
        layers: list[Layer],
        quantity: Decimal,
        movement_id: UUID,
        wanted: dict[UUID, Decimal] | None = None,
    ) -> list[Slice]:
        """Take units out of `layers` and record which receipts they came from."""
        picks = self._plan(layers, quantity, wanted)
        for layer_id, (_, _, part) in picks:
            self.repo.execute(
                "UPDATE stock_layer SET quantity_remaining = quantity_remaining - %(q)s "
                "WHERE org_id=%(org_id)s AND id=%(id)s",
                {"q": part, "id": layer_id},
            )
        slices = self._by_origin(picks)
        for origin, _, part in slices:
            self._lineage(movement_id, origin, part)
        return slices

    def _add_layers(
        self, warehouse_id: UUID, item_id: UUID, slices: list[Slice], movement_id: UUID
    ) -> None:
        for origin, received_at, quantity in slices:
            self.repo.execute(
                "INSERT INTO stock_layer (id, org_id, warehouse_id, item_id, origin_receipt_id, "
                "received_at, quantity_remaining) "
                "VALUES (%(id)s, %(org_id)s, %(w)s, %(i)s, %(o)s, %(at)s, %(q)s)",
                {
                    "id": uuid4(),
                    "w": warehouse_id,
                    "i": item_id,
                    "o": origin,
                    "at": received_at,
                    "q": quantity,
                },
            )
            self._lineage(movement_id, origin, quantity)

    def _audit(
        self,
        action: str,
        target_id: UUID,
        unit_id: UUID,
        after: dict[str, object],
        target_type: str = "stock_movement",
    ) -> None:
        AuditWriter(cast(AuditConnection, self.connection), self.scope).write(
            actor=AuditActor(ActorKind.USER, self.actor_id),
            action=action,
            target_type=target_type,
            target_id=target_id,
            bu_id=unit_id,
            outcome=Outcome.SUCCESS,
            after_source=after,
            after_fields=tuple(after),
        )

    def _reads(self, rows: list[tuple[object, ...]]) -> list[MovementRead]:
        identity = cast(IdentityAuthorizationConnection, self.connection)
        users = list({cast(UUID, r[16]) for r in rows})
        emails = emails_by_id(identity, users)
        names = names_by_id(identity, users)
        return [
            MovementRead(
                id=cast(UUID, r[0]),
                warehouse_id=cast(UUID, r[1]),
                item_id=cast(UUID, r[2]),
                item_description=cast(str, r[3]),
                uom_code=cast(str, r[4]),
                location_id=cast(UUID | None, r[5]),
                location_code=cast(str | None, r[6]),
                kind=cast(str, r[7]),
                quantity=cast(Decimal, r[8]),
                unit_cost=cast(Decimal | None, r[9]),
                currency=cast(str | None, r[10]),
                reason=cast(str, r[11]),
                source_type=cast(str, r[12]),
                source_id=cast(UUID | None, r[13]),
                reference=cast(str | None, r[14]),
                transfer_id=cast(UUID | None, r[15]),
                actor=ActorRead(
                    user_id=cast(UUID, r[16]),
                    email=emails[cast(UUID, r[16])],
                    name=names[cast(UUID, r[16])],
                ),
                occurred_at=cast(datetime, r[17]),
                value=cast(Decimal | None, r[18]),
                value_currency=cast(str | None, r[19]),
            )
            for r in rows
        ]

    def _one(self, movement_id: UUID) -> MovementRead:
        rows = self.repo.execute(
            MOVEMENT + "WHERE m.org_id=%(org_id)s AND m.id=%(id)s", {"id": movement_id}
        ).fetchall()
        return self._reads(rows)[0]

    # ---- commands ------------------------------------------------------------------------

    def receive(self, warehouse_id: UUID, body: ReceiptCreate) -> MovementRead:
        with self._tx():
            unit_id = self._source(warehouse_id, self._lock_warehouses([warehouse_id]))
            self._item(warehouse_id, unit_id, body.item_id)
            self._location(warehouse_id, body.location_id, "location_id")
            self._quantity(body.quantity)
            base = self._base("Set the organization's base currency before receiving.")
            if body.currency is not None and body.currency != base:
                raise _invalid(
                    "currency",
                    f"Stock is valued in the organization's base currency, {base}.",
                )
            if cast(int, body.unit_cost.normalize().as_tuple().exponent) < -currency_exponent(base):
                raise _invalid(
                    "unit_cost", f"Use at most {currency_exponent(base)} decimal places."
                )
            with localcontext(prec=50):
                cost = body.quantity * body.unit_cost
                if cost >= 10**14:  # NUMERIC(18,4)
                    raise _invalid("quantity", "The value of this receipt is too large.")
                value = quantize(cost, base)
            self._balance(warehouse_id, body.item_id)
            movement_id = self._move(
                warehouse_id,
                body.item_id,
                "receipt",
                body.quantity,
                body,
                location_id=body.location_id,
                unit_cost=body.unit_cost,
                currency=base,
                value=value,
                value_currency=base,
            )
            movement = self._one(movement_id)
            self._add_layers(  # a receipt is its own origin
                warehouse_id,
                body.item_id,
                [(movement_id, movement.occurred_at, body.quantity)],
                movement_id,
            )
            self._audit(
                "stock.receipt",
                movement_id,
                unit_id,
                {
                    "warehouse_id": str(warehouse_id),
                    "item_id": str(body.item_id),
                    "quantity": str(body.quantity),
                    "unit_cost": str(body.unit_cost),
                    "currency": base,
                    "value": str(value),
                    "reason": body.reason,
                },
            )
            return movement

    def dispose(self, warehouse_id: UUID, body: DisposalCreate) -> MovementRead:
        with self._tx():
            unit_id = self._source(warehouse_id, self._lock_warehouses([warehouse_id]))
            uom, _ = self._item(warehouse_id, unit_id, body.item_id)
            self._location(warehouse_id, body.location_id, "location_id")
            self._quantity(body.quantity)
            value, base = self._outbound(warehouse_id, body.item_id, uom, body.quantity)
            movement_id = self._move(
                warehouse_id,
                body.item_id,
                "disposal",
                -body.quantity,
                body,
                location_id=body.location_id,
                value=-value,
                value_currency=base,
            )
            self._consume(self._open_layers(warehouse_id, body.item_id), body.quantity, movement_id)
            self._audit(
                "stock.disposal",
                movement_id,
                unit_id,
                {
                    "warehouse_id": str(warehouse_id),
                    "item_id": str(body.item_id),
                    "quantity": str(body.quantity),
                    "value": str(value),
                    "currency": base,
                    "reason": body.reason,
                },
            )
            return self._one(movement_id)

    def transfer(self, warehouse_id: UUID, body: TransferCreate) -> TransferRead:
        to_id = body.to_warehouse_id
        with self._tx():
            found = self._lock_warehouses(sorted({warehouse_id, to_id}))
            unit_id = self._source(warehouse_id, found)
            # absent, foreign, itself, other unit or inactive: one answer, nothing revealed
            if to_id == warehouse_id or to_id not in found or found[to_id] != (unit_id, True):
                raise _invalid("to_warehouse_id", "Transfers stay within one unit.")
            uom, _ = self._item(warehouse_id, unit_id, body.item_id)
            self._item(to_id, unit_id, body.item_id)
            self._location(warehouse_id, body.from_location_id, "from_location_id")
            self._location(to_id, body.to_location_id, "to_location_id")
            self._quantity(body.quantity)
            for w in sorted((warehouse_id, to_id)):  # ascending id: no deadlock
                if w == warehouse_id:
                    value, base = self._outbound(w, body.item_id, uom, body.quantity)
                else:
                    self._balance(w, body.item_id)
            transfer_id, out_id, in_id = uuid4(), uuid4(), uuid4()
            self._move(
                warehouse_id,
                body.item_id,
                "transfer_out",
                -body.quantity,
                body,
                value=-value,
                value_currency=base,
                location_id=body.from_location_id,
                transfer_id=transfer_id,
                source_id=in_id,
                movement_id=out_id,
            )
            self._move(
                to_id,
                body.item_id,
                "transfer_in",
                body.quantity,
                body,
                value=value,  # D-28: arrives at the source's average
                value_currency=base,
                location_id=body.to_location_id,
                transfer_id=transfer_id,
                source_id=out_id,
                movement_id=in_id,
            )
            # same origins and received_at at the destination, so FIFO order survives the move
            slices = self._consume(
                self._open_layers(warehouse_id, body.item_id), body.quantity, out_id
            )
            self._add_layers(to_id, body.item_id, slices, in_id)
            self._audit(
                "stock.transfer",
                out_id,
                unit_id,
                {
                    "warehouse_id": str(warehouse_id),
                    "to_warehouse_id": str(to_id),
                    "item_id": str(body.item_id),
                    "quantity": str(body.quantity),
                    "value": str(value),
                    "currency": base,
                    "reason": body.reason,
                },
            )
            return TransferRead.model_validate(
                {"transfer_id": transfer_id, "out": self._one(out_id), "in": self._one(in_id)}
            )

    def assign(self, warehouse_id: UUID, body: AssignmentCreate) -> AssignmentRead:
        with self._tx():
            unit_id = self._source(warehouse_id, self._lock_warehouses([warehouse_id]))
            if body.project_id is None and body.custodian_id is None and not body.location_note:
                message = "Say who or where the stock goes: a project, a custodian or a location."
                raise ProblemError(
                    ErrorCode.VALIDATION_FAILED,
                    detail=message,
                    errors=(ProblemFieldError(field="project_id", message=message),),
                    checks={"problem": "target_required"},
                )
            uom, _ = self._item(warehouse_id, unit_id, body.item_id)
            self._location(warehouse_id, body.from_location_id, "from_location_id")
            self._quantity(body.quantity)
            wanted = self._override(body)
            if body.project_id is not None:
                self._project(body.project_id, unit_id)
            if body.custodian_id is not None and not user_exists(
                cast(IdentityAuthorizationConnection, self.connection),
                self.scope,
                body.custodian_id,
            ):
                raise _invalid("custodian_id", "Choose a person of this organization.")
            value, base = self._outbound(warehouse_id, body.item_id, uom, body.quantity)
            movement_id = self._move(
                warehouse_id,
                body.item_id,
                "assignment",
                -body.quantity,
                body,
                location_id=body.from_location_id,
                value=-value,
                value_currency=base,
            )
            layers = self._open_layers(warehouse_id, body.item_id)  # under the balance lock
            for origin, quantity in (wanted or {}).items():
                here = sum((r for _, o, _, r in layers if o == origin), Decimal(0))
                if here < quantity:
                    raise conflict(
                        "origin_unavailable",
                        f"Only {_plain(here)} {uom} of receipt {origin} are in this warehouse.",
                    )
            fifo = self._by_origin(self._plan(layers, body.quantity))
            slices = self._consume(layers, body.quantity, movement_id, wanted)
            self.repo.execute(
                "INSERT INTO stock_assignment "
                "(org_id, movement_id, project_id, custodian_id, location_note, override_reason) "
                "VALUES (%(org_id)s, %(m)s, %(p)s, %(c)s, %(n)s, %(why)s)",
                {
                    "why": body.override_reason,
                    "m": movement_id,
                    "p": body.project_id,
                    "c": body.custodian_id,
                    "n": body.location_note,
                },
            )
            after: dict[str, object] = {
                "warehouse_id": str(warehouse_id),
                "item_id": str(body.item_id),
                "quantity": str(body.quantity),
                "project_id": body.project_id and str(body.project_id),
                "custodian_id": body.custodian_id and str(body.custodian_id),
                "location_note": body.location_note,
                "value": str(value),
                "currency": base,
                "origins": _origin_list(slices),
                "reason": body.reason,
            }
            if wanted is not None:
                after |= {
                    "fifo_origins": _origin_list(fifo),
                    "override_reason": body.override_reason,
                }
            action = "stock.assignment" if wanted is None else "stock.assignment.fifo_override"
            self._audit(action, movement_id, unit_id, after)
            return self._assignment_reads(warehouse_id, movement_id=movement_id)[0]

    def _override(self, body: AssignmentCreate) -> dict[UUID, Decimal] | None:
        """The quantity named per origin, or None for strict FIFO. Shape only; stock comes later."""
        if body.origins is None:
            if body.override_reason is not None:
                raise _invalid("override_reason", "Give an override reason only with origins.")
            return None
        if body.override_reason is None:
            raise _invalid("override_reason", "Say why these units are taken out of FIFO order.")
        wanted: dict[UUID, Decimal] = {}
        for origin in body.origins:
            self._quantity(origin.quantity)
            if origin.origin_receipt_id in wanted:
                raise _invalid("origins", "Name each receipt once.")
            wanted[origin.origin_receipt_id] = origin.quantity
        if sum(wanted.values(), Decimal(0)) != body.quantity:
            message = "The receipt quantities must add up to the quantity assigned."
            raise ProblemError(
                ErrorCode.VALIDATION_FAILED,
                detail=message,
                errors=(ProblemFieldError(field="origins", message=message),),
                checks={"problem": "origins_mismatch"},
            )
        return wanted

    def _project(self, project_id: UUID, unit_id: UUID) -> None:
        """The project's unit is the warehouse's unit or beneath it (D-24)."""
        refused = _invalid("project_id", "Choose a project of this warehouse's unit.")
        try:
            project = ProjectService(self.connection, self.scope).get(project_id)
        except ProblemError as exc:
            raise refused from exc
        if unit_id not in OrgService(self.connection, self.scope).unit_chain(project.bu_id):
            raise refused

    def give_back(self, warehouse_id: UUID, body: ReturnCreate) -> MovementRead:
        with self._tx():
            unit_id = self._source(warehouse_id, self._lock_warehouses([warehouse_id]))
            found = self.repo.execute(
                "SELECT m.item_id, i.uom_code FROM stock_movement m JOIN catalogue_item i "
                "ON i.org_id = m.org_id AND i.id = m.item_id WHERE m.org_id=%(org_id)s "
                "AND m.id=%(id)s AND m.warehouse_id=%(w)s AND m.kind='assignment'",
                {"id": body.assignment_id, "w": warehouse_id},
            ).fetchone()
            if found is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            item_id, uom = cast(tuple[UUID, str], found)
            self._location(warehouse_id, body.location_id, "location_id")
            self._quantity(body.quantity)
            self._balance(warehouse_id, item_id)  # lock before reading what is still out
            # what the assignment took, less what earlier returns of it brought back, per origin
            still_out = cast(
                list[Slice],
                self.repo.execute(
                    "SELECT l.origin_receipt_id, r.occurred_at, "
                    "sum(CASE WHEN l.movement_id=%(a)s THEN l.quantity ELSE -l.quantity END) "
                    "FROM stock_movement_layer l JOIN stock_movement r "
                    "ON r.org_id = l.org_id AND r.id = l.origin_receipt_id "
                    "WHERE l.org_id=%(org_id)s AND (l.movement_id=%(a)s OR l.movement_id IN "
                    "(SELECT id FROM stock_movement WHERE org_id=%(org_id)s AND kind='return' "
                    "AND source_id=%(a)s)) GROUP BY l.origin_receipt_id, r.occurred_at "
                    "ORDER BY r.occurred_at DESC, l.origin_receipt_id DESC",
                    {"a": body.assignment_id},
                ).fetchall(),
            )
            returnable = sum((part for _, _, part in still_out), Decimal(0))
            if body.quantity > returnable:
                raise conflict(
                    "return_exceeds_assignment",
                    f"Only {_plain(returnable)} {uom} of that assignment are still out.",
                )
            base = self._base("Set the organization's base currency before moving stock.")
            totals = self.repo.execute(
                "SELECT -a.value, -a.quantity, (SELECT coalesce(sum(r.value), 0) "
                "FROM stock_movement r WHERE r.org_id = a.org_id AND r.source_id = a.id "
                "AND r.kind = 'return') FROM stock_movement a "
                "WHERE a.org_id=%(org_id)s AND a.id=%(a)s",
                {"a": body.assignment_id},
            ).fetchone()
            assert totals is not None
            assigned, assigned_quantity, returned = cast(tuple[Decimal, Decimal, Decimal], totals)
            value = _return_value(
                assigned, assigned_quantity, returned, body.quantity, returnable, base
            )
            slices: list[Slice] = []
            left = body.quantity
            for origin, received_at, part in still_out:  # newest origin first
                take = min(left, part)
                if take:
                    slices.append((origin, received_at, take))
                    left -= take
            movement_id = self._move(
                warehouse_id,
                item_id,
                "return",
                body.quantity,
                body,
                location_id=body.location_id,
                source_id=body.assignment_id,
                value=value,
                value_currency=base,
            )
            self._add_layers(warehouse_id, item_id, slices, movement_id)
            self._audit(
                "stock.return",
                movement_id,
                unit_id,
                {
                    "warehouse_id": str(warehouse_id),
                    "item_id": str(item_id),
                    "assignment_id": str(body.assignment_id),
                    "quantity": str(body.quantity),
                    "value": str(value),
                    "currency": base,
                    "reason": body.reason,
                },
            )
            return self._one(movement_id)

    # ---- stock counts (E14-S07, AST-010) -------------------------------------------------

    def _adjustment(
        self,
        on_hand: Decimal,
        value: Decimal,
        delta: Decimal,
        base: str,
        unit_cost: Decimal | None,
    ) -> tuple[Decimal, Decimal | None]:
        """(signed value, a gain's unit cost) for `delta` against the locked balance.

        A loss leaves like a disposal. A gain comes in at the current average; `unit_cost`
        values it only when nothing is held.
        """
        if delta < 0:
            return -_outbound_value(value, on_hand, -delta, base), None
        with localcontext(prec=50):
            if on_hand:
                worth = value * delta / on_hand
            else:
                assert unit_cost is not None  # the caller checked
                worth = unit_cost * delta
        if worth >= 10**14:  # NUMERIC(18,4)
            raise _invalid("counted_quantity", "The value of this count is too large.")
        gained = quantize(worth, base)
        cost = _average(gained, delta)
        assert cost is not None
        if cost >= 10**14:
            raise _invalid("counted_quantity", "The unit cost of this count is too large.")
        return gained, cost

    def _post_count(
        self,
        count: CountRead,
        on_hand: Decimal,
        balance_value: Decimal,
        base: str,
        movement_id: UUID,
    ) -> Decimal:
        """Write the adjustment movement, balance and layers. Caller holds the balance lock."""
        if on_hand + count.delta < 0:
            raise conflict("insufficient_stock", f"Only {_plain(on_hand)} on hand.")
        value, unit_cost = self._adjustment(
            on_hand, balance_value, count.delta, base, count.unit_cost
        )
        self._move(
            count.warehouse_id,
            count.item_id,
            "adjustment",
            count.delta,
            count,
            location_id=count.location_id,
            unit_cost=unit_cost,
            currency=None if unit_cost is None else base,
            value=value,
            value_currency=base,
            source_type="count",
            source_id=count.id,
            movement_id=movement_id,
        )
        if count.delta < 0:
            layers = self._open_layers(count.warehouse_id, count.item_id)
            self._consume(layers, -count.delta, movement_id)
        else:  # found units are their own origin and the newest
            self._add_layers(
                count.warehouse_id,
                count.item_id,
                [(movement_id, self._one(movement_id).occurred_at, count.delta)],
                movement_id,
            )
        return value

    def _count(self, warehouse_id: UUID, count_id: UUID, lock: str = "") -> CountRead:
        row = self.repo.execute(
            COUNT + "WHERE org_id=%(org_id)s AND warehouse_id=%(w)s AND id=%(id)s " + lock,
            {"w": warehouse_id, "id": count_id},
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return CountRead.model_validate(dict(zip(CountRead.model_fields, row, strict=True)))

    def count(self, warehouse_id: UUID, body: CountCreate) -> CountRead:
        with self._tx():
            unit_id = self._source(warehouse_id, self._lock_warehouses([warehouse_id]))
            self._item(warehouse_id, unit_id, body.item_id)
            self._location(warehouse_id, body.location_id, "location_id")
            self._quantity(body.counted_quantity, "counted_quantity")
            on_hand, balance_value = self._balance(warehouse_id, body.item_id)  # lock first
            delta = body.counted_quantity - on_hand
            if not delta:
                raise conflict("count_matches", "The count matches the stock on hand.")
            base = self._base("Set the organization's base currency before counting stock.")
            if delta < 0 or on_hand:
                if body.unit_cost is not None:
                    message = "Give a unit cost only for stock found where none was held."
                    raise ProblemError(
                        ErrorCode.VALIDATION_FAILED,
                        detail=message,
                        errors=(ProblemFieldError(field="unit_cost", message=message),),
                        checks={"problem": "unit_cost_not_applicable"},
                    )
            elif body.unit_cost is None:
                message = "Nothing is on hand: say what each found unit is worth."
                raise ProblemError(
                    ErrorCode.VALIDATION_FAILED,
                    detail=message,
                    errors=(ProblemFieldError(field="unit_cost", message=message),),
                    checks={"problem": "unit_cost_required"},
                )
            elif cast(int, body.unit_cost.normalize().as_tuple().exponent) < -currency_exponent(
                base
            ):
                raise _invalid(
                    "unit_cost", f"Use at most {currency_exponent(base)} decimal places."
                )
            value, _ = self._adjustment(on_hand, balance_value, delta, base, body.unit_cost)
            # a gain keeps what one unit was worth at the count, for an approval on an empty shelf
            stated = None
            if delta > 0:
                stated = _average(balance_value, on_hand) if on_hand else body.unit_cost
            setting = (
                OrgService(self.connection, self.scope)
                .effective_setting(unit_id, "stock.adjustment_approval_threshold")
                .value
            )
            threshold = None if setting is None else Decimal(str(setting))
            pending = threshold is not None and abs(value) >= threshold
            count_id, movement_id = uuid4(), None if pending else uuid4()
            params: dict[str, object] = {
                "id": count_id,
                "w": warehouse_id,
                "i": body.item_id,
                "loc": body.location_id,
                "counted": body.counted_quantity,
                "on_hand": on_hand,
                "delta": delta,
                "value": value,
                "cur": base,
                "cost": stated,
                "reason": body.reason,
                "ref": body.reference,
                "pending": pending,
                "threshold": threshold,
                "actor": self.actor_id,
            }
            # inserted as pending: a posted row must name its movement, which comes next
            try:
                self.repo.execute(
                    "INSERT INTO stock_count (id, org_id, warehouse_id, item_id, location_id, "
                    "counted_quantity, on_hand_at_count, delta, estimated_value, currency, "
                    "unit_cost, reason, reference, status, requires_approval, threshold, "
                    "requested_by) VALUES (%(id)s, %(org_id)s, %(w)s, %(i)s, %(loc)s, "
                    "%(counted)s, %(on_hand)s, %(delta)s, %(value)s, %(cur)s, %(cost)s, "
                    "%(reason)s, %(ref)s, 'pending', %(pending)s, %(threshold)s, %(actor)s)",
                    params,
                )
            except errors.NumericValueOutOfRange:
                raise _invalid("counted_quantity", "The unit cost on hand is too large.") from None
            made = self._count(warehouse_id, count_id)
            if movement_id is not None:  # below the threshold, or no approval configured
                self._post_count(made, on_hand, balance_value, base, movement_id)
                self.repo.execute(
                    "UPDATE stock_count SET status='posted', decided_by=requested_by, "
                    "decided_at=requested_at, movement_id=%(m)s "
                    "WHERE org_id=%(org_id)s AND id=%(id)s",
                    {"m": movement_id, "id": count_id},
                )
                made = self._count(warehouse_id, count_id)
            self._count_audit(
                "stock.count.requested" if pending else "stock.count.posted", made, unit_id
            )
            return made

    def _count_audit(self, action: str, count: CountRead, unit_id: UUID, **extra: object) -> None:
        after: dict[str, object] = {
            "warehouse_id": str(count.warehouse_id),
            "item_id": str(count.item_id),
            "counted_quantity": str(count.counted_quantity),
            "delta": str(count.delta),
            "estimated_value": str(count.estimated_value),
            "currency": count.currency,
            "reason": count.reason,
            "status": count.status,
        } | extra
        self._audit(action, count.id, unit_id, after, target_type="stock_count")

    def _undecided(self, warehouse_id: UUID, count_id: UUID) -> CountRead:
        """Lock the count; refuse the requester (D-37), then a second decision."""
        count = self._count(warehouse_id, count_id, "FOR UPDATE")
        if count.requested_by == self.actor_id:
            raise ProblemError(
                ErrorCode.FORBIDDEN,
                detail="Someone else must decide a count you entered.",
                checks={"problem": "self_approval"},
            )
        if count.status != "pending":
            raise conflict("count_decided", "This count has already been decided.")
        return count

    def _decide(
        self, count: CountRead, status: str, note: str | None, movement_id: UUID | None
    ) -> CountRead:
        self.repo.execute(
            "UPDATE stock_count SET status=%(s)s, decided_by=%(actor)s, decided_at=now(), "
            "decision_note=%(n)s, movement_id=%(m)s WHERE org_id=%(org_id)s AND id=%(id)s",
            {"s": status, "actor": self.actor_id, "n": note, "m": movement_id, "id": count.id},
        )
        return self._count(count.warehouse_id, count.id)

    def approve_count(self, warehouse_id: UUID, count_id: UUID, body: CountApprove) -> CountRead:
        """Re-apply the counted difference to the stock as it is now."""
        with self._tx():
            found = self._lock_warehouses([warehouse_id])
            count = self._undecided(warehouse_id, count_id)
            unit_id = self._source(warehouse_id, found)
            self._item(warehouse_id, unit_id, count.item_id)
            on_hand, balance_value = self._balance(warehouse_id, count.item_id)
            base = self._base("Set the organization's base currency before moving stock.")
            movement_id = uuid4()
            value = self._post_count(count, on_hand, balance_value, base, movement_id)
            made = self._decide(count, "posted", body.note, movement_id)
            self._count_audit(
                "stock.count.approved",
                made,
                unit_id,
                posted_value=str(value),
                movement_id=str(movement_id),
                note=body.note,
            )
            return made

    def reject_count(self, warehouse_id: UUID, count_id: UUID, body: CountReject) -> CountRead:
        with self._tx():
            unit_id = self._lock_warehouses([warehouse_id])[warehouse_id][0]
            count = self._undecided(warehouse_id, count_id)
            made = self._decide(count, "rejected", body.note, None)
            self._count_audit("stock.count.rejected", made, unit_id, note=body.note)
            return made

    # ---- reads ---------------------------------------------------------------------------

    def get_count(self, warehouse_id: UUID, count_id: UUID) -> CountRead:
        with self._tx():
            return self._count(warehouse_id, count_id)

    def counts(
        self, warehouse_id: UUID, *, status: str | None, cursor: str | None, page_size: int
    ) -> CountPage:
        after = _decode(cursor, ("at", "id"))
        with self._tx():
            rows = self.repo.execute(
                COUNT + "WHERE org_id=%(org_id)s AND warehouse_id=%(w)s "
                "AND (%(status)s::text IS NULL OR status=%(status)s) "
                "AND (%(after_id)s::uuid IS NULL OR (requested_at, id) < "
                "(%(after_at)s, %(after_id)s)) ORDER BY requested_at DESC, id DESC "
                "LIMIT %(limit)s",
                {
                    "w": warehouse_id,
                    "status": status,
                    "after_at": after and datetime.fromisoformat(after["at"]),
                    "after_id": after and UUID(after["id"]),
                    "limit": page_size + 1,
                },
            ).fetchall()
        found = [
            CountRead.model_validate(dict(zip(CountRead.model_fields, r, strict=True)))
            for r in rows[:page_size]
        ]
        more = len(rows) > page_size
        return CountPage(
            rows=found,
            next_cursor=_cursor({"at": found[-1].requested_at.isoformat(), "id": str(found[-1].id)})
            if more
            else None,
        )

    def _origins(self, movement_ids: list[UUID]) -> dict[UUID, list[LineageRow]]:
        rows = self.repo.execute(
            "SELECT l.movement_id, l.origin_receipt_id, r.occurred_at, l.quantity, r.reference, "
            "r.unit_cost, r.currency, r.source_type, r.source_id FROM stock_movement_layer l "
            "JOIN stock_movement r ON r.org_id = l.org_id AND r.id = l.origin_receipt_id "
            "WHERE l.org_id=%(org_id)s AND l.movement_id = ANY(%(ids)s) "
            "ORDER BY r.occurred_at, l.origin_receipt_id",
            {"ids": movement_ids},
        ).fetchall()
        found: dict[UUID, list[LineageRow]] = {}
        for r in rows:
            found.setdefault(cast(UUID, r[0]), []).append(
                LineageRow(
                    origin_receipt_id=cast(UUID, r[1]),
                    received_at=cast(datetime, r[2]),
                    quantity=cast(Decimal, r[3]),
                    receipt=ReceiptRead(
                        reference=cast(str | None, r[4]),
                        unit_cost=cast(Decimal, r[5]),
                        currency=cast(str, r[6]),
                        source_type=cast(str, r[7]),
                        source_id=cast(UUID | None, r[8]),
                    ),
                )
            )
        return found

    def lineage(self, warehouse_id: UUID, movement_id: UUID) -> list[LineageRow]:
        with self._tx():
            found = self.repo.execute(
                "SELECT 1 FROM stock_movement WHERE org_id=%(org_id)s AND id=%(id)s "
                "AND warehouse_id=%(w)s",
                {"id": movement_id, "w": warehouse_id},
            ).fetchone()
            if found is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            return self._origins([movement_id]).get(movement_id, [])

    def _assignment_reads(
        self,
        warehouse_id: UUID,
        *,
        movement_id: UUID | None = None,
        item_id: UUID | None = None,
        project_id: UUID | None = None,
        custodian_id: UUID | None = None,
        still_open: bool | None = None,
        override: bool | None = None,
        after: dict[str, str] | None = None,
        limit: int = 1,
    ) -> list[AssignmentRead]:
        rows = self.repo.execute(
            "SELECT m.id, a.project_id, a.custodian_id, a.location_note, back.quantity, "
            "a.override_reason "
            "FROM stock_assignment a "
            "JOIN stock_movement m ON m.org_id = a.org_id AND m.id = a.movement_id "
            "CROSS JOIN LATERAL (SELECT coalesce(sum(r.quantity), 0) AS quantity "
            "FROM stock_movement r WHERE r.org_id = m.org_id AND r.source_id = m.id "
            "AND r.kind = 'return') back "
            "WHERE a.org_id=%(org_id)s AND m.warehouse_id=%(w)s "
            "AND (%(id)s::uuid IS NULL OR m.id=%(id)s) "
            "AND (%(item)s::uuid IS NULL OR m.item_id=%(item)s) "
            "AND (%(project)s::uuid IS NULL OR a.project_id=%(project)s) "
            "AND (%(custodian)s::uuid IS NULL OR a.custodian_id=%(custodian)s) "
            "AND (%(open)s::boolean IS NULL OR (-m.quantity > back.quantity) = %(open)s) "
            "AND (%(override)s::boolean IS NULL "
            "OR (a.override_reason IS NOT NULL) = %(override)s) "
            "AND (%(after_id)s::uuid IS NULL OR (m.occurred_at, m.id) < "
            "(%(after_at)s, %(after_id)s)) ORDER BY m.occurred_at DESC, m.id DESC "
            "LIMIT %(limit)s",
            {
                "w": warehouse_id,
                "id": movement_id,
                "item": item_id,
                "project": project_id,
                "custodian": custodian_id,
                "open": still_open,
                "override": override,
                "after_at": after and datetime.fromisoformat(after["at"]),
                "after_id": after and UUID(after["id"]),
                "limit": limit,
            },
        ).fetchall()
        ids = [cast(UUID, r[0]) for r in rows]
        if not ids:
            return []
        movements = {
            m.id: m
            for m in self._reads(
                self.repo.execute(
                    MOVEMENT + "WHERE m.org_id=%(org_id)s AND m.id = ANY(%(ids)s)", {"ids": ids}
                ).fetchall()
            )
        }
        origins = self._origins(ids)
        identity = cast(IdentityAuthorizationConnection, self.connection)
        custodians = list({cast(UUID, r[2]) for r in rows if r[2] is not None})
        emails = emails_by_id(identity, custodians)
        names = names_by_id(identity, custodians)
        reads = []
        for mid, project, custodian, note, returned, why in cast(
            list[tuple[UUID, UUID | None, UUID | None, str | None, Decimal, str | None]], rows
        ):
            movement = movements[mid]
            reads.append(
                AssignmentRead(
                    **movement.model_dump(),
                    project_id=project,
                    custodian=None
                    if custodian is None
                    else CustodianRead(
                        user_id=custodian, email=emails[custodian], name=names[custodian]
                    ),
                    location_note=note,
                    returned_quantity=returned,
                    returnable_quantity=-movement.quantity - returned,
                    fifo_override=why is not None,
                    override_reason=why,
                    origins=[
                        OriginRead(
                            origin_receipt_id=o.origin_receipt_id,
                            received_at=o.received_at,
                            quantity=o.quantity,
                        )
                        for o in origins[mid]
                    ],
                )
            )
        return reads

    def assignments(
        self,
        warehouse_id: UUID,
        *,
        item_id: UUID | None = None,
        project_id: UUID | None = None,
        custodian_id: UUID | None = None,
        still_open: bool | None = None,
        override: bool | None = None,
        cursor: str | None = None,
        page_size: int = 50,
    ) -> AssignmentPage:
        after = _decode(cursor, ("at", "id"))
        with self._tx():
            rows = self._assignment_reads(
                warehouse_id,
                item_id=item_id,
                project_id=project_id,
                custodian_id=custodian_id,
                still_open=still_open,
                override=override,
                after=after,
                limit=page_size + 1,
            )
        page = rows[:page_size]
        return AssignmentPage(
            rows=page,
            next_cursor=_cursor({"at": page[-1].occurred_at.isoformat(), "id": str(page[-1].id)})
            if len(rows) > page_size
            else None,
        )

    def stock(
        self, warehouse_id: UUID, *, q: str = "", cursor: str | None = None, page_size: int = 50
    ) -> StockPage:
        after = _decode(cursor, ("description", "id"))
        like = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"
        params: dict[str, object] = {
            "w": warehouse_id,
            "q": like,
            "after_id": after and UUID(after["id"]),
            "after_description": after and after["description"],
            "limit": page_size + 1,
        }
        base = (
            "FROM stock_balance b JOIN catalogue_item i "
            "ON i.org_id = b.org_id AND i.id = b.item_id "
            "WHERE b.org_id=%(org_id)s AND b.warehouse_id=%(w)s AND b.quantity > 0 "
            "AND i.description ILIKE %(q)s"
        )
        with self._tx():
            total = self.repo.execute("SELECT count(*) " + base, params).fetchone()
            assert total is not None
            rows = self.repo.execute(
                "SELECT i.id, i.description, i.uom_code, i.category_code, b.quantity, "
                "b.value, b.currency "
                + base
                + " AND (%(after_id)s::uuid IS NULL OR (i.description, i.id) > "
                "(%(after_description)s, %(after_id)s)) "
                "ORDER BY i.description, i.id LIMIT %(limit)s",
                params,
            ).fetchall()
        page = [
            StockRow(
                item_id=cast(UUID, r[0]),
                description=cast(str, r[1]),
                uom_code=cast(str, r[2]),
                category_code=cast(str | None, r[3]),
                quantity=cast(Decimal, r[4]),
                value=cast(Decimal, r[5]),
                currency=cast(str, r[6]),
                average_cost=_average(cast(Decimal, r[5]), cast(Decimal, r[4])),
            )
            for r in rows[:page_size]
        ]
        more = len(rows) > page_size
        return StockPage(
            total=cast(int, total[0]),
            rows=page,
            next_cursor=_cursor({"description": page[-1].description, "id": str(page[-1].item_id)})
            if more
            else None,
        )

    def valuation(self, warehouse_id: UUID) -> WarehouseValuation:
        """The warehouse's total stock value and how many items it holds."""
        with self._tx():
            row = self.repo.execute(
                "SELECT coalesce(sum(value), 0::numeric(18,4)), count(*) FROM stock_balance "
                "WHERE org_id=%(org_id)s AND warehouse_id=%(w)s AND quantity > 0",
                {"w": warehouse_id},
            ).fetchone()
            assert row is not None
            return WarehouseValuation(
                currency=OrgService(self.connection, self.scope).base_currency(),
                total_value=cast(Decimal, row[0]),
                items=cast(int, row[1]),
            )

    def movements(
        self,
        warehouse_id: UUID,
        *,
        item_id: UUID | None = None,
        kind: str | None = None,
        cursor: str | None = None,
        page_size: int = 50,
    ) -> MovementPage:
        if kind is not None and kind not in KINDS:
            raise _invalid("kind", "Choose a movement kind from the list.")
        after = _decode(cursor, ("at", "id"))
        params: dict[str, object] = {
            "w": warehouse_id,
            "item": item_id,
            "kind": kind,
            "after_at": after and datetime.fromisoformat(after["at"]),
            "after_id": after and UUID(after["id"]),
            "limit": page_size + 1,
        }
        with self._tx():
            rows = self.repo.execute(
                MOVEMENT + "WHERE m.org_id=%(org_id)s AND m.warehouse_id=%(w)s "
                "AND (%(item)s::uuid IS NULL OR m.item_id=%(item)s) "
                "AND (%(kind)s::text IS NULL OR m.kind=%(kind)s) "
                "AND (%(after_id)s::uuid IS NULL OR (m.occurred_at, m.id) < "
                "(%(after_at)s, %(after_id)s)) ORDER BY m.occurred_at DESC, m.id DESC "
                "LIMIT %(limit)s",
                params,
            ).fetchall()
            page = self._reads(rows[:page_size])
        more = len(rows) > page_size
        return MovementPage(
            rows=page,
            next_cursor=_cursor({"at": page[-1].occurred_at.isoformat(), "id": str(page[-1].id)})
            if more
            else None,
        )
