"""Warehouse writes (one transaction, row lock, version check, audit) and keyset reads."""

import base64
import json
from contextlib import AbstractContextManager
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4

import psycopg
from psycopg import errors

from flo.kernel.audit import ActorKind, AuditActor, Outcome
from flo.kernel.audit.writer import AuditConnection, AuditWriter
from flo.kernel.authz import GrantedScopes
from flo.kernel.config import Settings
from flo.kernel.errors import ErrorCode, ProblemError, ProblemFieldError
from flo.kernel.money import quantize
from flo.kernel.tenancy.context import Scope
from flo.kernel.tenancy.rls import RlsSession, tenant_transaction
from flo.modules.assets.models import ASSET, WAREHOUSE, WarehouseRepository
from flo.modules.assets.schemas import (
    AssetCreate,
    AssetLocationRead,
    AssetPage,
    AssetPatch,
    AssetRead,
    AssetsFromPo,
    AssetsRead,
    CustodianRead,
    LocationCreate,
    LocationPatch,
    LocationRead,
    PoLineAssetsRead,
    WarehouseCreate,
    WarehousePage,
    WarehousePatch,
    WarehouseRead,
)
from flo.modules.assets.stock import StockService as StockService
from flo.modules.identity.service import (
    IdentityAuthorizationConnection,
    emails_by_id,
    names_by_id,
    user_exists,
)
from flo.modules.org.service import (
    MasterCodeUnusable,
    NumberingService,
    OrgService,
    assert_usable,
    today,
)
from flo.modules.projects.service import ProjectService
from flo.modules.purchasing.schemas import PoAssetSource
from flo.modules.purchasing.service import PurchaseOrderService, register_line_floor
from flo.modules.vendors.schemas import conflict, expected_version, stale

__all__ = ["AssetService", "StockService", "WarehouseService"]

type Conn = psycopg.Connection[tuple[object, ...]]

# every status from issue onwards: a superseded revision is refused by name
PO_ASSET_STATUSES = ("issued", "partially_delivered", "delivered", "accepted", "closed")


def _invalid(field: str, message: str) -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=field, message=message),),
        checks={"problem": "invalid_warehouse"},
    )


def _duplicate(what: str) -> ProblemError:
    return conflict("duplicate_code", f"That {what} code is already in use. Choose another code.")


def _prefix(q: str) -> str:
    return q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%"


class WarehouseService:
    def __init__(self, connection: Conn, scope: Scope, actor_id: UUID | None = None) -> None:
        self.connection = connection
        self.scope = scope
        self.actor_id = actor_id
        self.repo = WarehouseRepository(connection, scope)

    # ---- helpers -------------------------------------------------------------------------

    def _tx(self) -> AbstractContextManager[RlsSession]:
        return tenant_transaction(cast(RlsSession, self.connection), self.scope)

    def _lock(self, warehouse_id: UUID, version: str | None) -> tuple[UUID, int]:
        """Lock the warehouse row; 404 when absent or foreign, 409 on a stale version."""
        expected = expected_version(version, "warehouse")
        row = self.repo.execute(
            "SELECT unit_id, row_version FROM warehouse WHERE org_id=%(org_id)s AND id=%(id)s "
            "FOR UPDATE",
            {"id": warehouse_id},
        ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        if row[1] != expected:
            raise stale("warehouse")
        return cast(UUID, row[0]), row[1]

    def _audit(
        self,
        action: str,
        target_type: str,
        target_id: UUID,
        unit_id: UUID,
        after: dict[str, object],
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

    def _bump(self, warehouse_id: UUID) -> None:
        self.repo.execute(
            "UPDATE warehouse SET row_version=row_version+1, updated_at=now() "
            "WHERE org_id=%(org_id)s AND id=%(id)s",
            {"id": warehouse_id},
        )

    def _custodians(self, ids: list[UUID]) -> list[UUID]:
        unique = list(dict.fromkeys(ids))
        identity = cast(IdentityAuthorizationConnection, self.connection)
        for i, user_id in enumerate(unique):
            if not user_exists(identity, self.scope, user_id):
                raise _invalid(f"custodian_ids[{i}]", "Choose a user in this organization.")
        return unique

    def _categories(self, codes: list[str]) -> list[str]:
        out: dict[str, None] = {}
        for i, code in enumerate(codes):
            try:
                out[
                    assert_usable(self.connection, self.scope, "item_category", code, today()).code
                ] = None
            except MasterCodeUnusable as exc:
                raise _invalid(
                    f"category_codes[{i}]",
                    f"Item category {exc.code} is {exc.reason.replace('_', ' ')}.",
                ) from exc
        return sorted(out)

    def _set_members(
        self, warehouse_id: UUID, custodians: list[UUID] | None, categories: list[str] | None
    ) -> None:
        if custodians is not None:
            self.repo.execute(
                "DELETE FROM warehouse_custodian WHERE org_id=%(org_id)s AND warehouse_id=%(w)s",
                {"w": warehouse_id},
            )
            for user_id in custodians:
                self.repo.execute(
                    "INSERT INTO warehouse_custodian (org_id, warehouse_id, user_id, added_by) "
                    "VALUES (%(org_id)s, %(w)s, %(u)s, %(by)s)",
                    {"w": warehouse_id, "u": user_id, "by": self.actor_id},
                )
        if categories is not None:
            self.repo.execute(
                "DELETE FROM warehouse_category WHERE org_id=%(org_id)s AND warehouse_id=%(w)s",
                {"w": warehouse_id},
            )
            for code in categories:
                self.repo.execute(
                    "INSERT INTO warehouse_category (org_id, warehouse_id, category_code) "
                    "VALUES (%(org_id)s, %(w)s, %(c)s)",
                    {"w": warehouse_id, "c": code},
                )

    def _location(self, warehouse_id: UUID, body: LocationCreate) -> UUID:
        location_id = uuid4()
        self.repo.execute(
            "INSERT INTO warehouse_location (id, org_id, warehouse_id, code, name) "
            "VALUES (%(id)s, %(org_id)s, %(w)s, %(code)s, %(name)s)",
            {"id": location_id, "w": warehouse_id, "code": body.code, "name": body.name},
        )
        return location_id

    def _reads(self, rows: list[tuple[object, ...]]) -> list[WarehouseRead]:
        ids = [cast(UUID, r[0]) for r in rows]
        if not ids:
            return []
        params = {"ids": ids}
        locations = self.repo.execute(
            "SELECT warehouse_id, id, code, name, active FROM warehouse_location "
            "WHERE org_id=%(org_id)s AND warehouse_id = ANY(%(ids)s) ORDER BY code",
            params,
        ).fetchall()
        custodians = self.repo.execute(
            "SELECT warehouse_id, user_id FROM warehouse_custodian "
            "WHERE org_id=%(org_id)s AND warehouse_id = ANY(%(ids)s) ORDER BY added_at, user_id",
            params,
        ).fetchall()
        categories = self.repo.execute(
            "SELECT warehouse_id, category_code FROM warehouse_category "
            "WHERE org_id=%(org_id)s AND warehouse_id = ANY(%(ids)s) ORDER BY category_code",
            params,
        ).fetchall()
        users = list({cast(UUID, c[1]) for c in custodians})
        identity = cast(IdentityAuthorizationConnection, self.connection)
        emails = emails_by_id(identity, users)
        names = names_by_id(identity, users)
        return [
            WarehouseRead(
                id=cast(UUID, r[0]),
                unit_id=cast(UUID, r[1]),
                unit_code=cast(str, r[2]),
                code=cast(str, r[3]),
                name=cast(str, r[4]),
                active=cast(bool, r[5]),
                row_version=cast(int, r[6]),
                created_at=cast(datetime, r[7]),
                updated_at=cast(datetime, r[8]),
                custodians=[
                    CustodianRead(user_id=u, email=emails[u], name=names[u])
                    for w, u in ((c[0], cast(UUID, c[1])) for c in custodians)
                    if w == r[0]
                ],
                category_codes=[cast(str, c[1]) for c in categories if c[0] == r[0]],
                locations=[
                    LocationRead(
                        id=cast(UUID, loc[1]),
                        code=cast(str, loc[2]),
                        name=cast(str, loc[3]),
                        active=cast(bool, loc[4]),
                    )
                    for loc in locations
                    if loc[0] == r[0]
                ],
            )
            for r in rows
        ]

    def _one(self, warehouse_id: UUID) -> WarehouseRead:
        rows = self.repo.execute(
            WAREHOUSE + "WHERE w.org_id=%(org_id)s AND w.id=%(id)s", {"id": warehouse_id}
        ).fetchall()
        if not rows:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return self._reads(rows)[0]

    # ---- reads ---------------------------------------------------------------------------

    def unit_of(self, warehouse_id: UUID) -> UUID:
        """The owning unit, for authorization; 404 for an absent or foreign warehouse."""
        with self._tx():
            row = self.repo.execute(
                "SELECT unit_id FROM warehouse WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": warehouse_id},
            ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return cast(UUID, row[0])

    def get(self, warehouse_id: UUID) -> WarehouseRead:
        with self._tx():
            return self._one(warehouse_id)

    def list(
        self,
        granted: GrantedScopes,
        *,
        unit_id: UUID | None = None,
        active: bool | None = None,
        q: str = "",
        cursor: str | None = None,
        page_size: int = 50,
    ) -> WarehousePage:
        if not granted:
            return WarehousePage(total=0, rows=[], next_cursor=None)
        after_code: str | None = None
        after_id: UUID | None = None
        if cursor is not None:
            try:
                decoded = json.loads(base64.urlsafe_b64decode(cursor).decode())
                after_code, after_id = str(decoded["code"]), UUID(decoded["id"])
            except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                raise _invalid("cursor", "Invalid cursor. Restart paging.") from exc
        params: dict[str, object] = {
            "q": _prefix(q),
            "unit_id": unit_id,
            "active": active,
            "org_wide": granted.org_wide,
            "bu_ids": list(granted.bu_ids),
            "after_code": after_code,
            "after_id": after_id,
            "limit": page_size + 1,
        }
        filters = (
            "w.org_id=%(org_id)s AND (w.code ILIKE %(q)s OR w.name ILIKE %(q)s) "
            "AND (%(unit_id)s::uuid IS NULL OR w.unit_id=%(unit_id)s) "
            "AND (%(active)s::boolean IS NULL OR w.active=%(active)s) "
            "AND (%(org_wide)s OR w.unit_id = ANY(%(bu_ids)s::uuid[]))"
        )
        with self._tx():
            total = self.repo.execute(
                "SELECT count(*) FROM warehouse w WHERE " + filters, params
            ).fetchone()
            assert total is not None
            rows = self.repo.execute(
                WAREHOUSE + "WHERE " + filters + " AND (%(after_id)s::uuid IS NULL"
                " OR (w.code, w.id) > (%(after_code)s, %(after_id)s))"
                " ORDER BY w.code, w.id LIMIT %(limit)s",
                params,
            ).fetchall()
            page = self._reads(rows[:page_size])
        more = len(rows) > page_size
        next_cursor = (
            base64.urlsafe_b64encode(
                json.dumps({"code": page[-1].code, "id": str(page[-1].id)}).encode()
            ).decode()
            if more
            else None
        )
        return WarehousePage(total=cast(int, total[0]), rows=page, next_cursor=next_cursor)

    # ---- writes --------------------------------------------------------------------------

    def create(self, body: WarehouseCreate) -> WarehouseRead:
        unit = OrgService(self.connection, self.scope).get_unit(body.unit_id)  # 404 if foreign
        if not unit.active:
            raise conflict("unit_inactive", "The owning unit is inactive. Choose an active unit.")
        codes = [loc.code for loc in body.locations]
        if len(set(codes)) != len(codes):
            dup = next(i for i, c in enumerate(codes) if codes.index(c) != i)
            raise _invalid(
                f"locations[{dup}].code", "Location codes must be unique in the warehouse."
            )
        warehouse_id = uuid4()
        try:
            with self._tx():
                custodians = self._custodians(body.custodian_ids)
                categories = self._categories(body.category_codes)
                self.repo.execute(
                    "INSERT INTO warehouse (id, org_id, unit_id, code, name, created_by) "
                    "VALUES (%(id)s, %(org_id)s, %(unit)s, %(code)s, %(name)s, %(by)s)",
                    {
                        "id": warehouse_id,
                        "unit": unit.id,
                        "code": body.code,
                        "name": body.name,
                        "by": self.actor_id,
                    },
                )
                self._set_members(warehouse_id, custodians, categories)
                for location in body.locations:
                    self._location(warehouse_id, location)
                self._audit(
                    "warehouse.create",
                    "warehouse",
                    warehouse_id,
                    unit.id,
                    {
                        "unit_id": str(unit.id),
                        "code": body.code,
                        "name": body.name,
                        "active": True,
                        "custodian_ids": [str(u) for u in custodians],
                        "category_codes": categories,
                        "location_codes": codes,
                    },
                )
                return self._one(warehouse_id)
        except errors.UniqueViolation:
            raise _duplicate("warehouse") from None

    def update(
        self, warehouse_id: UUID, body: WarehousePatch, version: str | None
    ) -> WarehouseRead:
        with self._tx():
            unit_id, _ = self._lock(warehouse_id, version)
            before = self._one(warehouse_id)
            changed: dict[str, object] = {}
            sets = ""
            if body.name is not None and body.name != before.name:
                changed["name"] = body.name
                sets += ", name=%(name)s"
            if body.active is not None and body.active != before.active:
                changed["active"] = body.active
                sets += ", active=%(active)s"
            if body.active is False and before.active:
                on_hand = self.repo.execute(
                    "SELECT 1 FROM stock_balance WHERE org_id=%(org_id)s "
                    "AND warehouse_id=%(id)s AND quantity > 0 LIMIT 1",
                    {"id": warehouse_id},
                ).fetchone()
                if on_hand:
                    raise conflict(
                        "stock_on_hand",
                        "Move or dispose of the stock in this warehouse before deactivating it.",
                    )
            custodians = (
                None if body.custodian_ids is None else self._custodians(body.custodian_ids)
            )
            categories = (
                None if body.category_codes is None else self._categories(body.category_codes)
            )
            if categories:  # [] accepts every item, so it only widens
                stranded = self.repo.execute(
                    "SELECT DISTINCT coalesce(i.category_code, 'uncategorised') "
                    "FROM stock_balance b JOIN catalogue_item i "
                    "ON i.org_id=b.org_id AND i.id=b.item_id WHERE b.org_id=%(org_id)s "
                    "AND b.warehouse_id=%(id)s AND b.quantity > 0 "
                    "AND (i.category_code IS NULL OR NOT (i.category_code = ANY(%(keep)s))) "
                    "ORDER BY 1 LIMIT 1",
                    {"id": warehouse_id, "keep": categories},
                ).fetchone()
                if stranded:
                    raise conflict(
                        "category_in_use",
                        f"Item category {stranded[0]} still has stock here. "
                        "Move or dispose of it before dropping the category.",
                    )
            if custodians is not None:
                changed["custodian_ids"] = [str(u) for u in custodians]
            if categories is not None:
                changed["category_codes"] = categories
            self.repo.execute(
                "UPDATE warehouse SET row_version=row_version+1, updated_at=now()"
                + sets
                + " WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": warehouse_id, "name": body.name, "active": body.active},
            )
            self._set_members(warehouse_id, custodians, categories)
            action = "warehouse.update"
            if "active" in changed:
                action = "warehouse.reactivate" if changed["active"] else "warehouse.deactivate"
            self._audit(action, "warehouse", warehouse_id, unit_id, changed)
            return self._one(warehouse_id)

    def add_location(
        self, warehouse_id: UUID, body: LocationCreate, version: str | None
    ) -> WarehouseRead:
        try:
            with self._tx():
                unit_id, _ = self._lock(warehouse_id, version)
                location_id = self._location(warehouse_id, body)
                self._bump(warehouse_id)
                self._audit(
                    "warehouse.location.create",
                    "warehouse_location",
                    location_id,
                    unit_id,
                    {"warehouse_id": str(warehouse_id), "code": body.code, "name": body.name},
                )
                return self._one(warehouse_id)
        except errors.UniqueViolation:
            raise _duplicate("location") from None

    def update_location(
        self, warehouse_id: UUID, location_id: UUID, body: LocationPatch, version: str | None
    ) -> WarehouseRead:
        with self._tx():
            unit_id, _ = self._lock(warehouse_id, version)
            row = self.repo.execute(
                "SELECT 1 FROM warehouse_location WHERE org_id=%(org_id)s "
                "AND warehouse_id=%(w)s AND id=%(id)s FOR UPDATE",
                {"w": warehouse_id, "id": location_id},
            ).fetchone()
            if row is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            changed = body.model_dump(exclude_none=True)
            if changed:
                self.repo.execute(
                    "UPDATE warehouse_location SET "
                    + ", ".join(f"{f}=%({f})s" for f in changed)
                    + " WHERE org_id=%(org_id)s AND id=%(id)s",
                    changed | {"id": location_id},
                )
            self._bump(warehouse_id)
            self._audit(
                "warehouse.location.update", "warehouse_location", location_id, unit_id, changed
            )
            return self._one(warehouse_id)


# ---- fixed-asset register (E14-S05) ---------------------------------------------------------

FIELDS = (
    "description",
    "category_code",
    "status_code",
    "project_id",
    "purchase_cost",
    "currency",
    "acquisition_date",
    "location_id",
    "custodian_id",
    "serial_number",
)


def _bad(field: str, message: str, problem: str = "invalid_asset") -> ProblemError:
    return ProblemError(
        ErrorCode.VALIDATION_FAILED,
        detail=message,
        errors=(ProblemFieldError(field=field, message=message),),
        checks={"problem": problem},
    )


def _json(value: object) -> object:
    return str(value) if isinstance(value, (UUID, Decimal, date)) else value


class AssetService:
    def __init__(
        self,
        connection: Conn,
        scope: Scope,
        actor_id: UUID | None = None,
        settings: Settings | None = None,
    ) -> None:
        self.connection = connection
        self.scope = scope
        self.actor_id = actor_id
        self.settings = settings
        self.repo = WarehouseRepository(connection, scope)  # a plain scoped executor

    def _tx(self) -> AbstractContextManager[RlsSession]:
        return tenant_transaction(cast(RlsSession, self.connection), self.scope)

    # ---- validation ----------------------------------------------------------------------

    def _money(self, vals: dict[str, object], *, creating: bool) -> None:
        """Cost and currency travel together; the currency is the organization's base (D-22)."""
        cost, currency = vals.get("purchase_cost"), vals.get("currency")
        if not creating and ("purchase_cost" in vals) != ("currency" in vals):
            missing = "currency" if "purchase_cost" in vals else "purchase_cost"
            raise _bad(missing, "Enter the purchase cost with its currency, or neither.")
        if cost is None:
            if currency is not None:
                raise _bad(
                    "purchase_cost", "Enter the purchase cost with its currency, or neither."
                )
            return
        base = OrgService(self.connection, self.scope).base_currency()
        if base is None:
            raise conflict(
                "base_currency_unset",
                "The organization has no base currency. Ask an organization administrator "
                "to set it before recording a purchase cost.",
            )
        if currency is None and creating:
            currency = vals["currency"] = base
        if currency != base:
            raise _bad(
                "currency",
                f"Assets record purchase cost in the organization's base currency, {base}.",
                "currency_not_base",
            )
        assert isinstance(cost, Decimal)
        if quantize(cost, base) != cost:
            raise _bad("purchase_cost", f"{base} allows fewer decimal places. Round the cost.")

    def _links(self, unit_id: UUID, vals: dict[str, object]) -> None:
        for field, kind in (("category_code", "item_category"), ("status_code", "asset_status")):
            code = vals.get(field)
            if code is None:
                continue
            try:
                vals[field] = assert_usable(
                    self.connection, self.scope, kind, str(code), today()
                ).code
            except MasterCodeUnusable as exc:
                raise _bad(field, f"{exc.code} is {exc.reason.replace('_', ' ')}.") from exc
        when = vals.get("acquisition_date")
        if isinstance(when, date) and when > today():
            raise _bad("acquisition_date", "Acquisition date cannot be in the future.")
        project = vals.get("project_id")
        if project is not None:
            try:
                same = ProjectService(self.connection, self.scope).get(cast(UUID, project))
            except ProblemError as exc:
                if exc.code != ErrorCode.NOT_FOUND:
                    raise
                same = None
            if same is None or same.bu_id != unit_id:  # one answer: no existence oracle
                raise _bad("project_id", "Choose a project of this unit.")
        location = vals.get("location_id")
        if (
            location is not None
            and self.repo.execute(
                "SELECT 1 FROM warehouse_location l JOIN warehouse w "
                "ON w.org_id=l.org_id AND w.id=l.warehouse_id "
                "WHERE l.org_id=%(org_id)s AND l.id=%(id)s AND l.active AND w.unit_id=%(unit)s",
                {"id": location, "unit": unit_id},
            ).fetchone()
            is None
        ):
            raise _bad("location_id", "Choose an active location in a warehouse of this unit.")
        custodian = vals.get("custodian_id")
        if custodian is not None and not user_exists(
            cast(IdentityAuthorizationConnection, self.connection),
            self.scope,
            cast(UUID, custodian),
        ):
            raise _bad("custodian_id", "Choose a user in this organization.")

    def _validated(self, unit_id: UUID, vals: dict[str, object], *, creating: bool) -> None:
        self._money(vals, creating=creating)
        self._links(unit_id, vals)

    # ---- audit and reads -----------------------------------------------------------------

    def _audit(
        self,
        action: str,
        asset_id: UUID,
        unit_id: UUID,
        after: dict[str, object],
        before: dict[str, object] | None = None,
    ) -> None:
        AuditWriter(cast(AuditConnection, self.connection), self.scope).write(
            actor=AuditActor(ActorKind.USER, self.actor_id),
            action=action,
            target_type="fixed_asset",
            target_id=asset_id,
            bu_id=unit_id,
            outcome=Outcome.SUCCESS,
            before_source=before,
            before_fields=tuple(before) if before is not None else (),
            after_source=after,
            after_fields=tuple(after),
        )

    def _reads(self, rows: list[tuple[Any, ...]]) -> list[AssetRead]:
        if not rows:
            return []
        places: dict[Any, tuple[Any, ...]] = {
            r[0]: r[1:]
            for r in self.repo.execute(
                "SELECT l.id, l.code, l.warehouse_id, w.code FROM warehouse_location l "
                "JOIN warehouse w ON w.org_id=l.org_id AND w.id=l.warehouse_id "
                "WHERE l.org_id=%(org_id)s AND l.id = ANY(%(ids)s)",
                {"ids": [r[13] for r in rows if r[13] is not None]},
            ).fetchall()
        }
        users = list({cast(UUID, r[14]) for r in rows if r[14] is not None})
        identity = cast(IdentityAuthorizationConnection, self.connection)
        emails, names = emails_by_id(identity, users), names_by_id(identity, users)
        return [
            AssetRead(
                id=r[0],
                unit_id=r[1],
                unit_code=r[2],
                asset_number=r[3],
                description=r[4],
                category_code=r[5],
                status_code=r[6],
                project_id=r[7],
                po_id=r[8],
                po_line_no=r[9],
                purchase_cost=r[10],
                currency=r[11],
                acquisition_date=r[12],
                location=None
                if r[13] is None
                else AssetLocationRead(
                    id=r[13],
                    code=places[r[13]][0],
                    warehouse_id=places[r[13]][1],
                    warehouse_code=places[r[13]][2],
                ),
                custodian=None
                if r[14] is None
                else CustodianRead(user_id=r[14], email=emails[r[14]], name=names[r[14]]),
                serial_number=r[15],
                row_version=r[16],
                created_at=r[17],
                updated_at=r[18],
            )
            for r in rows
        ]

    def _one(self, asset_id: UUID) -> AssetRead:
        rows = self.repo.execute(
            ASSET + "WHERE a.org_id=%(org_id)s AND a.id=%(id)s", {"id": asset_id}
        ).fetchall()
        if not rows:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return self._reads(rows)[0]

    def unit_of(self, asset_id: UUID) -> UUID:
        """The owning unit, for authorization; 404 for an absent or foreign asset."""
        with self._tx():
            row = self.repo.execute(
                "SELECT unit_id FROM fixed_asset WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": asset_id},
            ).fetchone()
        if row is None:
            raise ProblemError(ErrorCode.NOT_FOUND)
        return cast(UUID, row[0])

    def get(self, asset_id: UUID) -> AssetRead:
        with self._tx():
            return self._one(asset_id)

    def list(
        self,
        granted: GrantedScopes,
        *,
        unit_id: UUID | None = None,
        status_code: str | None = None,
        category_code: str | None = None,
        project_id: UUID | None = None,
        location_id: UUID | None = None,
        custodian_id: UUID | None = None,
        po_id: UUID | None = None,
        po_line_no: int | None = None,
        q: str = "",
        cursor: str | None = None,
        page_size: int = 50,
    ) -> AssetPage:
        if not granted:
            return AssetPage(total=0, rows=[], next_cursor=None)
        after_number: str | None = None
        after_id: UUID | None = None
        if cursor is not None:
            try:
                decoded = json.loads(base64.urlsafe_b64decode(cursor).decode())
                after_number, after_id = str(decoded["n"]), UUID(decoded["id"])
            except (ValueError, KeyError, TypeError, UnicodeError) as exc:
                raise _bad("cursor", "Invalid cursor. Restart paging.") from exc
        params: dict[str, object] = {
            "q": _prefix(q),
            "unit_id": unit_id,
            "status": status_code,
            "category": category_code,
            "project": project_id,
            "location": location_id,
            "custodian": custodian_id,
            "po": po_id,
            "po_line": po_line_no,
            "org_wide": granted.org_wide,
            "bu_ids": list(granted.bu_ids),
            "after_number": after_number,
            "after_id": after_id,
            "limit": page_size + 1,
        }
        filters = (
            "a.org_id=%(org_id)s AND (a.asset_number ILIKE %(q)s OR a.description ILIKE %(q)s "
            "OR a.serial_number ILIKE %(q)s) "
            "AND (%(unit_id)s::uuid IS NULL OR a.unit_id=%(unit_id)s) "
            "AND (%(status)s::text IS NULL OR a.status_code=%(status)s) "
            "AND (%(category)s::text IS NULL OR a.category_code=%(category)s) "
            "AND (%(project)s::uuid IS NULL OR a.project_id=%(project)s) "
            "AND (%(location)s::uuid IS NULL OR a.location_id=%(location)s) "
            "AND (%(custodian)s::uuid IS NULL OR a.custodian_id=%(custodian)s) "
            "AND (%(po)s::uuid IS NULL OR a.po_id=%(po)s) "
            "AND (%(po_line)s::int IS NULL OR a.po_line_no=%(po_line)s) "
            "AND (%(org_wide)s OR a.unit_id = ANY(%(bu_ids)s::uuid[]))"
        )
        with self._tx():
            total = self.repo.execute(
                "SELECT count(*) FROM fixed_asset a WHERE " + filters, params
            ).fetchone()
            assert total is not None
            rows = self.repo.execute(
                ASSET + "WHERE " + filters + " AND (%(after_id)s::uuid IS NULL"
                " OR (a.asset_number, a.id) > (%(after_number)s, %(after_id)s))"
                " ORDER BY a.asset_number, a.id LIMIT %(limit)s",
                params,
            ).fetchall()
            page = self._reads(rows[:page_size])
        next_cursor = (
            base64.urlsafe_b64encode(
                json.dumps({"n": page[-1].asset_number, "id": str(page[-1].id)}).encode()
            ).decode()
            if len(rows) > page_size
            else None
        )
        return AssetPage(total=cast(int, total[0]), rows=page, next_cursor=next_cursor)

    # ---- writes --------------------------------------------------------------------------

    def create(self, body: AssetCreate) -> AssetRead:
        unit = OrgService(self.connection, self.scope).get_unit(body.unit_id)  # 404 if foreign
        if not unit.active:
            raise conflict("unit_inactive", "The owning unit is inactive. Choose an active unit.")
        vals: dict[str, object] = {f: getattr(body, f) for f in FIELDS}
        asset_id = uuid4()
        with self._tx():
            self._validated(unit.id, vals, creating=True)
            # commits on its own connection: a rolled-back create leaves a gap, never a reuse
            number = NumberingService(self.settings or Settings(), self.scope).allocate(
                unit.id, "asset", today()
            )
            self._insert(asset_id, unit.id, number, vals)
            after = {"unit_id": str(unit.id), "asset_number": number} | {
                k: _json(v) for k, v in vals.items() if v is not None
            }
            self._audit("asset.create", asset_id, unit.id, after)
            return self._one(asset_id)

    # ---- assets from a purchase order line (E14-S06) ---------------------------------------

    def _source(self, po_id: UUID, line_no: int) -> PoAssetSource:
        return PurchaseOrderService(self.connection, self.scope, self.actor_id).asset_source(
            po_id, line_no
        )

    def _made(self, source: PoAssetSource) -> tuple[int, Decimal]:
        """(assets, their total cost) for the line across every revision of its PO."""
        row = self.repo.execute(
            "SELECT count(*), coalesce(sum(purchase_cost), 0) FROM fixed_asset "
            "WHERE org_id=%(org_id)s AND po_id = ANY(%(ids)s) AND po_line_no=%(no)s",
            {"ids": source.revision_ids, "no": source.line_no},
        ).fetchone()
        assert row is not None
        return cast(int, row[0]), cast(Decimal, row[1])

    def create_from_po(self, body: AssetsFromPo) -> AssetsRead:
        """One asset per unit of an issued line; each takes its share of the unallocated cost."""
        with self._tx():
            source = self._source(body.po_id, body.line_no)  # locks the PO header: count after
            if source.status == "superseded":
                raise conflict("po_superseded", "Create assets from the current revision.")
            if source.status not in PO_ASSET_STATUSES:
                raise conflict("po_not_issued", "Assets come only from an issued purchase order.")
            total, currency = source.line_total_base, source.base_currency
            if source.base_frozen_at is None or total is None or currency is None:
                raise conflict(
                    "po_not_converted",
                    "This purchase order has no recorded base-currency amount.",
                )
            if source.quantity != source.quantity.to_integral_value():
                raise conflict(
                    "po_line_not_countable",
                    "Only a line with a whole quantity can become assets, one for each unit.",
                )
            unit = OrgService(self.connection, self.scope).get_unit(source.unit_id)
            if not unit.active:
                raise conflict("unit_inactive", "The owning unit is inactive.")
            created, spent = self._made(source)
            left = max(int(source.quantity) - created, 0)
            if body.quantity > left:
                raise ProblemError(
                    ErrorCode.CONFLICT,
                    detail=f"This line has {left} unit(s) left to turn into assets.",
                    checks={"problem": "po_line_exhausted", "remaining": str(left)},
                )
            shared: dict[str, object] = {
                f: getattr(body, f)
                for f in (
                    "category_code",
                    "status_code",
                    "acquisition_date",
                    "location_id",
                    "custodian_id",
                )
            }
            self._links(unit.id, shared)
            issued = source.first_issued_at
            if issued is not None and body.acquisition_date < issued.astimezone(UTC).date():
                raise _bad(
                    "acquisition_date",
                    "Acquisition date cannot be before the purchase order was issued.",
                    "acquisition_before_issue",
                )
            pool = total - spent
            if pool < 0:
                raise conflict(
                    "po_line_overallocated",
                    "The assets already created cost more than this line is now worth.",
                )
            numbering = NumberingService(self.settings or Settings(), self.scope)
            items: list[AssetRead] = []
            for k in range(1, body.quantity + 1):
                # D-32: cumulative rounding of the remaining pool, so the line sums exactly
                upto = quantize(pool * k / left, currency)
                cost = upto - quantize(pool * (k - 1) / left, currency)
                vals = shared | {
                    "description": body.description or source.description.strip()[:500],
                    "project_id": source.project_id,
                    "purchase_cost": cost,
                    "currency": currency,
                    "serial_number": body.serial_numbers[k - 1] if body.serial_numbers else None,
                }
                asset_id = uuid4()
                number = numbering.allocate(unit.id, "asset", today())
                self._insert(asset_id, unit.id, number, vals, source.po_id, source.line_no)
                self._audit(
                    "asset.create_from_po",
                    asset_id,
                    unit.id,
                    {
                        "asset_number": number,
                        "po_id": str(source.po_id),
                        "revision": source.revision,
                        "line_no": source.line_no,
                        "k": k,
                        "R": left,
                        "L": str(total),
                        "S": str(spent),
                        "purchase_cost": str(cost),
                    },
                )
                items.append(self._one(asset_id))
            return AssetsRead(items=items)

    def po_line_assets(self, po_id: UUID, line_no: int) -> PoLineAssetsRead:
        # ponytail: reuses the locking read, so a GET briefly holds the PO header; add a
        # lock=False argument to asset_source if this read ever gets busy.
        with self._tx():
            source = self._source(po_id, line_no)
            created, spent = self._made(source)
        total = source.line_total_base
        return PoLineAssetsRead(
            quantity=source.quantity,
            created=created,
            allocated=spent,
            line_total_base=total,
            currency=None if total is None else source.base_currency,
            variance=total - spent if total is not None and created == source.quantity else None,
        )

    def _insert(
        self,
        asset_id: UUID,
        unit_id: UUID,
        number: str,
        vals: dict[str, object],
        po_id: UUID | None = None,
        po_line_no: int | None = None,
    ) -> None:
        self.repo.execute(
            "INSERT INTO fixed_asset (id, org_id, unit_id, asset_number, created_by, po_id, "
            "po_line_no, "
            + ", ".join(FIELDS)
            + ") VALUES (%(id)s, %(org_id)s, %(unit)s, %(number)s, %(by)s, %(po)s, %(po_line)s, "
            + ", ".join(f"%({f})s" for f in FIELDS)
            + ")",
            vals
            | {
                "id": asset_id,
                "unit": unit_id,
                "number": number,
                "by": self.actor_id,
                "po": po_id,
                "po_line": po_line_no,
            },
        )

    def update(self, asset_id: UUID, body: AssetPatch, version: str | None) -> AssetRead:
        expected = expected_version(version, "asset")
        sent = body.model_fields_set
        vals: dict[str, object] = {f: getattr(body, f) for f in FIELDS if f in sent}
        if "description" in vals and vals["description"] is None:
            raise _bad("description", "Enter a description.")
        with self._tx():
            row = self.repo.execute(
                "SELECT unit_id, row_version, po_id, "
                + ", ".join(FIELDS)
                + " FROM fixed_asset WHERE org_id=%(org_id)s AND id=%(id)s FOR UPDATE",
                {"id": asset_id},
            ).fetchone()
            if row is None:
                raise ProblemError(ErrorCode.NOT_FOUND)
            if row[1] != expected:
                raise stale("asset")
            unit_id = cast(UUID, row[0])
            current = dict(zip(FIELDS, row[3:], strict=True))
            if row[2] is not None:  # bought on a PO; the trigger is the backstop
                for field in ("purchase_cost", "currency", "project_id"):
                    if field in vals and vals[field] != current[field]:
                        message = f"{field} comes from the purchase order and cannot be changed."
                        raise ProblemError(
                            ErrorCode.CONFLICT,
                            detail=message,
                            errors=(ProblemFieldError(field=field, message=message),),
                            checks={"problem": "po_sourced_locked", "field": field},
                        )
            self._validated(unit_id, vals, creating=False)
            changed = {k for k, v in vals.items() if current[k] != v}
            if changed & {"purchase_cost", "currency"}:
                changed |= {"purchase_cost", "currency"}  # a pair: the audit shows both
            if not changed:
                return self._one(asset_id)
            new = current | vals
            self.repo.execute(
                "UPDATE fixed_asset SET row_version=row_version+1, updated_at=now(), "
                + ", ".join(f"{f}=%({f})s" for f in sorted(changed))
                + " WHERE org_id=%(org_id)s AND id=%(id)s",
                {"id": asset_id} | {f: new[f] for f in changed},
            )
            self._audit(
                "asset.update",
                asset_id,
                unit_id,
                {f: _json(new[f]) for f in sorted(changed)},
                {f: _json(current[f]) for f in sorted(changed)},
            )
            return self._one(asset_id)


def _asset_floor(
    conn: Conn, scope: Scope, revision_ids: list[UUID], line_no: int, new_quantity: Decimal
) -> None:
    """A change order may not take a PO line below the assets already made from it (E14-S06)."""
    row = (
        WarehouseRepository(conn, scope)
        .execute(
            "SELECT count(*) FROM fixed_asset WHERE org_id=%(org_id)s "
            "AND po_id = ANY(%(ids)s) AND po_line_no=%(no)s",
            {"ids": revision_ids, "no": line_no},
        )
        .fetchone()
    )
    assert row is not None
    made = cast(int, row[0])
    if new_quantity < made:
        raise conflict(
            "line_below_assets",
            f"Line {line_no} already has {made} asset(s); its quantity cannot go below that.",
        )


register_line_floor(_asset_floor)
