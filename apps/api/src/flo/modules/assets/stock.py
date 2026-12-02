"""Stock movements: append-only history, in-transaction balance, guarded outbound stock."""

import base64
import json
from contextlib import AbstractContextManager
from datetime import datetime
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

import psycopg
from psycopg import errors

from flo.kernel.audit import ActorKind, AuditActor, Outcome
from flo.kernel.audit.writer import AuditConnection, AuditWriter
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.money import currency_exponent
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.assets.models import WarehouseRepository
from flo.modules.assets.schemas import (
    ActorRead,
    DisposalCreate,
    MovementPage,
    MovementRead,
    ReceiptCreate,
    StockPage,
    StockRow,
    TransferCreate,
    TransferRead,
)
from flo.modules.identity.service import IdentityAuthorizationConnection, emails_by_id, names_by_id
from flo.modules.org.service import OrgService
from flo.modules.requisitions.service import CatalogueService
from flo.modules.vendors.schemas import conflict

__all__ = ["StockService"]

type Conn = psycopg.Connection[tuple[object, ...]]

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
    "m.reference, m.transfer_id, m.actor_id, m.occurred_at FROM stock_movement m "
    "JOIN catalogue_item i ON i.org_id = m.org_id AND i.id = m.item_id "
    "LEFT JOIN warehouse_location l ON l.org_id = m.org_id AND l.id = m.location_id "
)


def _invalid(field: str, message: str) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=field, message=message),),
        checks={"problem": "invalid_stock"},
    )


def _plain(value: Decimal) -> str:
    return format(value.normalize(), "f")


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
    def _quantity(quantity: Decimal) -> None:
        exponent = cast(int, quantity.as_tuple().exponent)
        if exponent < -4:
            raise _invalid("quantity", "Use at most 4 decimal places.")

    def _balance(self, warehouse_id: UUID, item_id: UUID) -> Decimal:
        """Upsert then lock the balance row (lock before validate); returns on hand."""
        params = {"w": warehouse_id, "i": item_id}
        self.repo.execute(
            "INSERT INTO stock_balance (org_id, warehouse_id, item_id, quantity) "
            "VALUES (%(org_id)s, %(w)s, %(i)s, 0) ON CONFLICT DO NOTHING",
            params,
        )
        row = self.repo.execute(
            "SELECT quantity FROM stock_balance WHERE org_id=%(org_id)s "
            "AND warehouse_id=%(w)s AND item_id=%(i)s FOR UPDATE",
            params,
        ).fetchone()
        assert row is not None
        return cast(Decimal, row[0])

    def _outbound(self, warehouse_id: UUID, item_id: UUID, uom: str, quantity: Decimal) -> None:
        on_hand = self._balance(warehouse_id, item_id)  # the lock comes first
        if on_hand < quantity:
            raise conflict("insufficient_stock", f"Only {_plain(on_hand)} {uom} on hand.")

    def _move(
        self,
        warehouse_id: UUID,
        item_id: UUID,
        kind: str,
        signed: Decimal,
        body: ReceiptCreate | DisposalCreate | TransferCreate,
        *,
        location_id: UUID | None,
        unit_cost: Decimal | None = None,
        currency: str | None = None,
        transfer_id: UUID | None = None,
        source_id: UUID | None = None,
        movement_id: UUID | None = None,
    ) -> UUID:
        movement_id = movement_id or uuid4()
        self.repo.execute(
            "INSERT INTO stock_movement (id, org_id, warehouse_id, item_id, location_id, kind, "
            "quantity, unit_cost, currency, reason, source_type, source_id, reference, "
            "transfer_id, actor_id) VALUES (%(id)s, %(org_id)s, %(w)s, %(i)s, %(loc)s, %(kind)s, "
            "%(q)s, %(cost)s, %(cur)s, %(reason)s, %(st)s, %(sid)s, %(ref)s, %(t)s, %(actor)s)",
            {
                "id": movement_id,
                "w": warehouse_id,
                "i": item_id,
                "loc": location_id,
                "kind": kind,
                "q": signed,
                "cost": unit_cost,
                "cur": currency,
                "reason": body.reason,
                "st": "manual" if source_id is None else "movement",
                "sid": source_id,
                "ref": body.reference,
                "t": transfer_id,
                "actor": self.actor_id,
            },
        )
        try:
            self.repo.execute(
                "UPDATE stock_balance SET quantity = quantity + %(q)s, updated_at=now() "
                "WHERE org_id=%(org_id)s AND warehouse_id=%(w)s AND item_id=%(i)s",
                {"q": signed, "w": warehouse_id, "i": item_id},
            )
        except errors.NumericValueOutOfRange:  # the sum, not the request, overflows NUMERIC(18,4)
            raise _invalid("quantity", "The quantity on hand would be too large.") from None
        return movement_id

    def _audit(self, action: str, target_id: UUID, unit_id: UUID, after: dict[str, object]) -> None:
        AuditWriter(cast(AuditConnection, self.connection), self.scope).write(
            actor=AuditActor(ActorKind.USER, self.actor_id),
            action=action,
            target_type="stock_movement",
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
            base = OrgService(self.connection, self.scope).base_currency()
            if base is None:
                raise conflict(
                    "base_currency_unset", "Set the organization's base currency before receiving."
                )
            if body.currency is not None and body.currency != base:
                raise _invalid(
                    "currency",
                    f"Stock is valued in the organization's base currency, {base}.",
                )
            if cast(int, body.unit_cost.normalize().as_tuple().exponent) < -currency_exponent(base):
                raise _invalid(
                    "unit_cost", f"Use at most {currency_exponent(base)} decimal places."
                )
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
                    "reason": body.reason,
                },
            )
            return self._one(movement_id)

    def dispose(self, warehouse_id: UUID, body: DisposalCreate) -> MovementRead:
        with self._tx():
            unit_id = self._source(warehouse_id, self._lock_warehouses([warehouse_id]))
            uom, _ = self._item(warehouse_id, unit_id, body.item_id)
            self._location(warehouse_id, body.location_id, "location_id")
            self._quantity(body.quantity)
            self._outbound(warehouse_id, body.item_id, uom, body.quantity)
            movement_id = self._move(
                warehouse_id,
                body.item_id,
                "disposal",
                -body.quantity,
                body,
                location_id=body.location_id,
            )
            self._audit(
                "stock.disposal",
                movement_id,
                unit_id,
                {
                    "warehouse_id": str(warehouse_id),
                    "item_id": str(body.item_id),
                    "quantity": str(body.quantity),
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
                    self._outbound(w, body.item_id, uom, body.quantity)
                else:
                    self._balance(w, body.item_id)
            transfer_id, out_id, in_id = uuid4(), uuid4(), uuid4()
            self._move(
                warehouse_id,
                body.item_id,
                "transfer_out",
                -body.quantity,
                body,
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
                location_id=body.to_location_id,
                transfer_id=transfer_id,
                source_id=out_id,
                movement_id=in_id,
            )
            self._audit(
                "stock.transfer",
                out_id,
                unit_id,
                {
                    "warehouse_id": str(warehouse_id),
                    "to_warehouse_id": str(to_id),
                    "item_id": str(body.item_id),
                    "quantity": str(body.quantity),
                    "reason": body.reason,
                },
            )
            return TransferRead.model_validate(
                {"transfer_id": transfer_id, "out": self._one(out_id), "in": self._one(in_id)}
            )

    # ---- reads ---------------------------------------------------------------------------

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
                "SELECT i.id, i.description, i.uom_code, i.category_code, b.quantity "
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
