"""
Every change to an item's status or a stock quantity goes through this module
(or circulation/services.py). Views never write ``status`` or ``quantity`` directly.

Each function opens a transaction, re-reads the row it is about to change, checks
the rules, writes, and records a StockMovement / history entry. Rule violations
raise an InventoryError subclass whose message is safe to show to the user.
"""

from decimal import Decimal

from django.core.exceptions import ValidationError
from django.core.validators import DecimalValidator
from django.db import transaction
from django.utils import timezone

from accounts.models import Role
from accounts.scoping import require_role

from .models import (
    OPEN_MAINTENANCE,
    QTY,
    Condition,
    Item,
    Kind,
    MaintenanceKind,
    MaintenanceRecord,
    MaintenanceStatus,
    Reason,
    Status,
    StockLot,
    StockMovement,
)


class InventoryError(Exception):
    """A business rule was broken. ``str(error)`` is a user-facing message."""


class NotAvailable(InventoryError):
    pass


class InsufficientStock(InventoryError):
    pass


class NoSeatsAvailable(InventoryError):
    pass


class AlreadyReturned(InventoryError):
    pass


class InvalidOperation(InventoryError):
    pass


def fmt_qty(value):
    value = Decimal(value).normalize()
    return f"{value:f}"


def to_quantity(value, *, allow_zero=False):
    quantity = Decimal(str(value))
    try:
        # SQLite stores any size, but values beyond the column's limits can't be read back.
        DecimalValidator(**QTY)(quantity)
    except ValidationError as error:
        raise InvalidOperation(error.messages[0]) from None
    if quantity < 0 or (quantity == 0 and not allow_zero):
        raise InvalidOperation("Quantity must be greater than zero.")
    return quantity


def lock_item(item):
    """Re-read an item inside the current transaction (a row lock on databases that support it)."""
    return Item.objects.select_for_update().select_related("category", "department").get(pk=item.pk)


def _require_stock(item):
    if item.kind != Kind.STOCK:
        raise InvalidOperation("Only stock items have quantities.")
    if item.status == Status.DISPOSED:
        raise InvalidOperation("This item has been disposed of.")


def _move(item, lot, delta, reason, by, note="", checkout=None, stocktake=None):
    return StockMovement.objects.create(
        item=item,
        lot=lot,
        delta=delta,
        reason=reason,
        note=note[:255],
        checkout=checkout,
        stocktake=stocktake,
        created_by=by,
    )


# ---------------------------------------------------------------------------
# Stock
# ---------------------------------------------------------------------------


def receive_stock(
    *,
    item,
    by,
    quantity,
    lot_number="",
    expiry_date=None,
    location=None,
    unit_cost=None,
    supplier="",
    received_on=None,
    note="",
    reason=Reason.RECEIVE,
    stocktake=None,
):
    """Add stock. Merges into an existing lot with the same lot number, expiry and location."""
    quantity = to_quantity(quantity)
    with transaction.atomic():
        item = lock_item(item)
        require_role(by, item.department_id, Role.STAFF)
        _require_stock(item)
        lot = (
            StockLot.objects.filter(
                item=item, lot_number=lot_number, expiry_date=expiry_date, location=location
            )
            .order_by("pk")
            .first()
        )
        if lot is None:
            lot = StockLot(
                item=item,
                lot_number=lot_number,
                expiry_date=expiry_date,
                location=location,
                unit_cost=unit_cost,
                supplier=supplier,
                received_on=received_on or timezone.localdate(),
            )
        lot.quantity = (lot.quantity or Decimal("0")) + quantity
        lot.save()
        _move(item, lot, quantity, reason, by, note, stocktake=stocktake)
        return lot


def consume_stock(
    *, item, by, quantity, reason=Reason.USE, note="", lot=None, location=None, checkout=None, stocktake=None
):
    """
    Take stock out, all or nothing.

    Without ``lot``, takes from the earliest-expiring lot first and skips expired
    lots (those must be written off, or chosen explicitly). Returns the movements.
    """
    quantity = to_quantity(quantity)
    with transaction.atomic():
        item = lock_item(item)
        require_role(by, item.department_id, Role.STAFF)
        _require_stock(item)
        lots = StockLot.objects.filter(item=item, quantity__gt=0)
        expired_total = Decimal("0")
        if location is not None:
            lots = lots.filter(location=location)
        if lot is not None:
            lots = lots.filter(pk=lot.pk)
        elif reason != Reason.ADJUST:
            expired = lots.filter(expiry_date__lt=timezone.localdate())
            expired_total = sum((lt.quantity for lt in expired), Decimal("0"))
            lots = lots.exclude(pk__in=expired.values("pk"))
        lots = list(lots.select_for_update())
        available = sum((lt.quantity for lt in lots), Decimal("0"))
        if available < quantity:
            message = f"Only {fmt_qty(available)} {item.unit} available; {fmt_qty(quantity)} requested."
            if lot is None and expired_total:
                message += (
                    f" A further {fmt_qty(expired_total)} {item.unit} is in expired lots — "
                    "write it off or choose the lot explicitly."
                )
            raise InsufficientStock(message)

        movements = []
        remaining = quantity
        for current in lots:
            take = min(current.quantity, remaining)
            current.quantity -= take
            current.save()
            movements.append(
                _move(item, current, -take, reason, by, note, checkout=checkout, stocktake=stocktake)
            )
            remaining -= take
            if remaining == 0:
                break
        return movements


def adjust_lot(*, lot, by, new_quantity, note="", stocktake=None):
    """Set a lot to a counted quantity, recording the difference."""
    new_quantity = to_quantity(new_quantity, allow_zero=True)
    with transaction.atomic():
        item = lock_item(lot.item)
        require_role(by, item.department_id, Role.STAFF)
        _require_stock(item)
        lot = StockLot.objects.select_for_update().get(pk=lot.pk, item=item)
        delta = new_quantity - lot.quantity
        if delta:
            lot.quantity = new_quantity
            lot.save()
            _move(item, lot, delta, Reason.ADJUST, by, note or "Count adjusted", stocktake=stocktake)
        return lot


def write_off_lot(*, lot, by, quantity=None, note=""):
    """Remove stock that is expired, damaged or lost. Defaults to the whole lot."""
    with transaction.atomic():
        item = lock_item(lot.item)
        require_role(by, item.department_id, Role.HEAD)
        _require_stock(item)
        lot = StockLot.objects.select_for_update().get(pk=lot.pk, item=item)
        quantity = lot.quantity if quantity in (None, "") else to_quantity(quantity)
        if quantity <= 0:
            raise InvalidOperation("This lot is already empty.")
        if quantity > lot.quantity:
            raise InsufficientStock(f"The lot only holds {fmt_qty(lot.quantity)} {item.unit}.")
        lot.quantity -= quantity
        lot.save()
        _move(item, lot, -quantity, Reason.WRITE_OFF, by, note or "Written off")
        return lot


def adjust_stock_total(*, item, by, delta, note="", location=None, stocktake=None):
    """Apply a counted difference to an item's stock, optionally in one location (stock-takes)."""
    delta = Decimal(delta)
    if delta > 0:
        return receive_stock(
            item=item,
            by=by,
            quantity=delta,
            location=location,
            note=note,
            reason=Reason.ADJUST,
            stocktake=stocktake,
        )
    if delta < 0:
        return consume_stock(
            item=item,
            by=by,
            quantity=-delta,
            location=location,
            reason=Reason.ADJUST,
            note=note,
            stocktake=stocktake,
        )
    return None


# ---------------------------------------------------------------------------
# Lifecycle
# ---------------------------------------------------------------------------


def dispose_item(*, item, by, method, disposed_on=None, note=""):
    """Retire an item. Remaining stock is written off. Items are kept for the record, never deleted."""
    with transaction.atomic():
        item = lock_item(item)
        require_role(by, item.department_id, Role.HEAD)
        if item.status == Status.DISPOSED:
            raise InvalidOperation("This item has already been disposed of.")
        if item.checkouts.filter(returned_at__isnull=True).exists():
            raise InvalidOperation("Return all open loans of this item before disposing of it.")
        if item.kind == Kind.STOCK:
            for lot in item.lots.filter(quantity__gt=0):
                _move(item, lot, -lot.quantity, Reason.WRITE_OFF, by, f"Item disposed: {method}")
                lot.quantity = Decimal("0")
                lot.save()
        for record in item.maintenance.filter(status__in=OPEN_MAINTENANCE):
            record.status = MaintenanceStatus.NOT_REPAIRABLE
            record.completed_on = timezone.localdate()
            record.save()
        item.status = Status.DISPOSED
        item.disposed_on = disposed_on or timezone.localdate()
        item.disposal_method = method
        item.disposal_note = note
        item._change_reason = f"Disposed ({method})"
        item.save()
        return item


def mark_seen(*, item, by, reason="Marked as seen"):
    """Record that someone physically saw the item. A missing item that turns up becomes available."""
    with transaction.atomic():
        item = lock_item(item)
        require_role(by, item.department_id, Role.STAFF)
        item.last_seen_at = timezone.now()
        if item.status == Status.MISSING:
            item.status = Status.AVAILABLE
            reason = f"{reason}; found"
        item._change_reason = reason
        item.save()
        return item


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------


def open_maintenance(*, item, by, kind=MaintenanceKind.REPAIR, problem, out_of_service=True, vendor=""):
    with transaction.atomic():
        item = lock_item(item)
        require_role(by, item.department_id, Role.STAFF)
        if item.status == Status.DISPOSED:
            raise InvalidOperation("This item has been disposed of.")
        if item.kind == Kind.LICENSE:
            raise InvalidOperation("Licences don't have maintenance records.")
        out_of_service = out_of_service and item.kind == Kind.ASSET
        if out_of_service:
            if item.status == Status.CHECKED_OUT:
                raise InvalidOperation("Return the item before taking it out of service.")
            item.status = Status.IN_REPAIR
            item._change_reason = f"{MaintenanceKind(kind).label} reported"
            item.save()
        return MaintenanceRecord.objects.create(
            item=item,
            kind=kind,
            problem=problem,
            out_of_service=out_of_service,
            vendor=vendor,
            reported_by=by,
        )


def update_maintenance(*, record, by, status, vendor=None, cost=None, note=""):
    """Move an open record between Reported / In progress / Waiting for parts."""
    if status not in OPEN_MAINTENANCE:
        raise InvalidOperation("Use 'close' to finish a maintenance record.")
    with transaction.atomic():
        record = MaintenanceRecord.objects.select_for_update().get(pk=record.pk)
        require_role(by, record.item.department_id, Role.STAFF)
        if not record.is_open:
            raise InvalidOperation("This record is already closed.")
        record.status = status
        if vendor is not None:
            record.vendor = vendor
        if cost is not None:
            record.cost = cost
        if note:
            record.resolution = f"{record.resolution}\n{note}".strip()
        record.save()
        return record


def close_maintenance(*, record, by, outcome, resolution="", cost=None, condition="", completed_on=None):
    """
    Finish a maintenance record. DONE puts the item back in service (if nothing else
    keeps it out); NOT_REPAIRABLE marks it broken and leaves it out of service for disposal.
    """
    if outcome not in (MaintenanceStatus.DONE, MaintenanceStatus.NOT_REPAIRABLE):
        raise InvalidOperation("Outcome must be done or not repairable.")
    with transaction.atomic():
        record = MaintenanceRecord.objects.select_for_update().get(pk=record.pk)
        item = lock_item(record.item)
        require_role(by, item.department_id, Role.STAFF)
        if not record.is_open:
            raise InvalidOperation("This record is already closed.")
        record.status = outcome
        record.resolution = resolution
        record.completed_on = completed_on or timezone.localdate()
        if cost is not None:
            record.cost = cost
        record.save()

        changed = False
        if outcome == MaintenanceStatus.NOT_REPAIRABLE:
            item.condition = Condition.BROKEN
            changed = True
        else:
            if condition:
                item.condition = condition
                changed = True
            still_out = item.maintenance.filter(status__in=OPEN_MAINTENANCE, out_of_service=True).exists()
            if item.status == Status.IN_REPAIR and not still_out:
                item.status = Status.AVAILABLE
                changed = True
        if changed:
            item.last_seen_at = timezone.now()
            item._change_reason = f"{record.get_kind_display()} closed: {record.get_status_display()}"
            item.save()
        return record
