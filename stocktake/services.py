"""
Stock-takes (physical audits): start one for a department, verify/count items,
then close it, optionally applying stock differences and marking unverified
assets as missing.
"""

from decimal import Decimal

from django.db import IntegrityError, transaction
from django.db.models import Q, Sum
from django.utils import timezone

from accounts.models import Role
from accounts.scoping import require_role
from inventory.models import Item, Kind, Status, StockLot
from inventory.services import InvalidOperation, adjust_stock_total, to_quantity

from .models import StockTake, StockTakeLine


def expected_quantity(item, location=None):
    if item.kind == Kind.ASSET:
        return Decimal("1")
    lots = StockLot.objects.filter(item=item)
    if location is not None:
        lots = lots.filter(location=location)
    return lots.aggregate(total=Sum("quantity"))["total"] or Decimal("0")


def start_stocktake(*, department, by, title, location=None, note=""):
    require_role(by, department.pk, Role.HEAD)
    items = (
        Item.objects.filter(department=department).exclude(status=Status.DISPOSED).exclude(kind=Kind.LICENSE)
    )
    if location is not None:
        items = items.filter(Q(home_location=location) | Q(lots__location=location)).distinct()
    try:
        with transaction.atomic():
            stocktake = StockTake.objects.create(
                department=department, title=title, location=location, started_by=by, note=note
            )
            StockTakeLine.objects.bulk_create(
                StockTakeLine(
                    stocktake=stocktake, item=item, expected_quantity=expected_quantity(item, location)
                )
                for item in items
            )
    except IntegrityError:
        raise InvalidOperation(f"{department.name} already has a stock-take in progress.") from None
    return stocktake


def _open_stocktake(stocktake):
    stocktake = StockTake.objects.select_for_update().get(pk=stocktake.pk)
    if not stocktake.is_open:
        raise InvalidOperation("This stock-take is closed.")
    return stocktake


def record_count(*, line, by, counted_quantity=None, found_location=None, note=""):
    """Verify one line. Assets count as 1; stock needs the counted quantity."""
    with transaction.atomic():
        line = StockTakeLine.objects.select_related("item", "stocktake").get(pk=line.pk)
        _open_stocktake(line.stocktake)
        require_role(by, line.stocktake.department_id, Role.STAFF)
        item = line.item
        if item.kind == Kind.ASSET:
            line.counted_quantity = Decimal("1")
        else:
            if counted_quantity in (None, ""):
                raise InvalidOperation("Enter the counted quantity.")
            line.counted_quantity = to_quantity(counted_quantity, allow_zero=True)
        line.verified_at = timezone.now()
        line.verified_by = by
        line.found_location = found_location
        line.note = note[:255]
        line.save()

        item.last_seen_at = line.verified_at
        if item.status == Status.MISSING:
            item.status = Status.AVAILABLE
            item._change_reason = f"Found during stock-take: {line.stocktake}"
        else:
            item._change_reason = f"Seen during stock-take: {line.stocktake}"
        item.save()
        return line


def clear_count(*, line, by):
    with transaction.atomic():
        line = StockTakeLine.objects.select_related("stocktake").get(pk=line.pk)
        _open_stocktake(line.stocktake)
        require_role(by, line.stocktake.department_id, Role.STAFF)
        line.counted_quantity = None
        line.verified_at = None
        line.verified_by = None
        line.save()
        return line


def find_line_for_code(*, stocktake, by, code):
    """
    Resolve a scanned tag / serial / label URL to a line of this stock-take.
    An item of the department that isn't on the list is added as 'unexpected'.
    """
    from core.scan import extract_tag

    require_role(by, stocktake.department_id, Role.STAFF)
    code = (code or "").strip()
    if not code:
        raise InvalidOperation("Scan or type a tag.")
    tag = extract_tag(code)
    item = Item.objects.filter(tag__iexact=tag).first()
    scanned = item.tag if item else code  # don't reveal another department's tag for a serial
    if item is None:
        item = Item.objects.filter(serial_number__iexact=code).exclude(serial_number="").first()
    if item is None:
        raise InvalidOperation(f"No item with tag or serial '{code}'.")
    if item.department_id != stocktake.department_id:
        raise InvalidOperation(f"{scanned} belongs to another department.")
    if item.kind == Kind.LICENSE:
        raise InvalidOperation("Licences are not counted in stock-takes.")
    with transaction.atomic():
        _open_stocktake(stocktake)
        line, created = StockTakeLine.objects.get_or_create(
            stocktake=stocktake,
            item=item,
            defaults={"expected_quantity": Decimal("0"), "unexpected": True},
        )
    return line


def close_stocktake(*, stocktake, by, apply_adjustments=False, mark_missing=False):
    """
    Close the stock-take. With ``apply_adjustments``, counted stock differences are
    applied to the item totals. With ``mark_missing``, available assets that were
    not verified become MISSING (loaned and in-repair assets are accounted for).
    """
    require_role(by, stocktake.department_id, Role.HEAD)
    summary = {"adjusted": 0, "missing": 0}
    with transaction.atomic():
        stocktake = _open_stocktake(stocktake)
        lines = stocktake.lines.select_related("item")
        for line in lines:
            item = line.item
            if item.kind == Kind.STOCK and apply_adjustments and line.is_verified:
                # With a location, only the stock kept in that location was counted.
                delta = line.counted_quantity - expected_quantity(item, stocktake.location)
                if delta:
                    adjust_stock_total(
                        item=item,
                        by=by,
                        delta=delta,
                        location=stocktake.location,
                        note=f"Stock-take: {stocktake}",
                        stocktake=stocktake,
                    )
                    summary["adjusted"] += 1
            elif item.kind == Kind.ASSET and mark_missing and not line.is_verified:
                item.refresh_from_db()
                if item.status == Status.AVAILABLE:
                    item.status = Status.MISSING
                    item._change_reason = f"Not found in stock-take: {stocktake}"
                    item.save()
                    summary["missing"] += 1
        stocktake.closed_at = timezone.now()
        stocktake.closed_by = by
        stocktake.save()
    return summary
