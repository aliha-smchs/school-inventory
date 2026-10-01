"""
Loans: checking assets, stock and licence seats out to people or locations, and
returning them. Same rules as inventory/services.py: one transaction per call,
re-read the rows, check, write, raise an InventoryError on a broken rule.
"""

from datetime import timedelta
from decimal import Decimal

from django.db import transaction
from django.utils import timezone

from accounts.models import Role
from accounts.scoping import require_role
from inventory.models import Kind, Reason, Status, StockLot
from inventory.services import (
    AlreadyReturned,
    InvalidOperation,
    NoSeatsAvailable,
    NotAvailable,
    _move,
    consume_stock,
    fmt_qty,
    lock_item,
    to_quantity,
)

from .models import Checkout


def default_due_date(item, today=None):
    days = item.category.default_loan_days
    if not days:
        return None
    return (today or timezone.localdate()) + timedelta(days=days)


def checkout_item(
    *,
    item,
    by,
    person=None,
    location=None,
    quantity=1,
    due_on=None,
    note="",
    condition_out="",
    lent_at=None,
):
    """Lend an item. ``lent_at`` back-dates the loan (loan imports); it defaults to now."""
    if (person is None) == (location is None):
        raise InvalidOperation("Choose exactly one borrower: a person or a location.")
    if lent_at is not None and lent_at > timezone.now():
        raise InvalidOperation("The lend date can't be in the future.")
    quantity = to_quantity(quantity)
    with transaction.atomic():
        item = lock_item(item)
        require_role(by, item.department_id, Role.STAFF)
        if not item.category.loanable:
            raise InvalidOperation(f"Items in '{item.category.name}' can't be checked out.")
        if person is not None and not person.is_active:
            raise InvalidOperation(f"{person.full_name} is no longer active.")
        if item.status == Status.DISPOSED:
            raise NotAvailable("This item has been disposed of.")

        if item.kind == Kind.ASSET:
            if quantity != 1:
                raise InvalidOperation("An asset is checked out one at a time.")
            if item.status != Status.AVAILABLE:
                raise NotAvailable(f"{item.tag} is not available ({item.get_status_display().lower()}).")
            item.status = Status.CHECKED_OUT
            item.last_seen_at = timezone.now()
            item._change_reason = f"Checked out to {person or location}"
            item.save()
            condition_out = condition_out or item.condition
        elif item.kind == Kind.LICENSE:
            if quantity != 1:
                raise InvalidOperation("Licence seats are assigned one at a time.")
            if item.seat_count is not None and item.seats_used() >= item.seat_count:
                raise NoSeatsAvailable(f"All {item.seat_count} seats of {item.name} are in use.")

        checkout = Checkout.objects.create(
            item=item,
            quantity=quantity,
            person=person,
            location=location,
            due_on=due_on,
            note=note,
            condition_out=condition_out if item.kind == Kind.ASSET else "",
            checked_out_by=by,
            checked_out_at=lent_at or timezone.now(),
        )
        if item.kind == Kind.STOCK:
            consume_stock(item=item, by=by, quantity=quantity, reason=Reason.LEND, checkout=checkout)
        return checkout


def return_checkout(*, checkout, by, returned_quantity=None, lost_quantity=0, condition_in="", note=""):
    """
    Close a loan. For stock, ``returned_quantity`` goes back into the lots it came from
    and ``lost_quantity`` is recorded as not returned. For an asset, a lost quantity of 1
    marks the asset missing.
    """
    lost = Decimal(str(lost_quantity or 0))
    with transaction.atomic():
        checkout = Checkout.objects.select_for_update().get(pk=checkout.pk)
        if checkout.returned_at is not None:
            raise AlreadyReturned("This loan has already been returned.")
        item = lock_item(checkout.item)
        require_role(by, item.department_id, Role.STAFF)

        if returned_quantity in (None, ""):
            returned = checkout.quantity - lost
        else:
            returned = Decimal(str(returned_quantity))
        if returned < 0 or lost < 0 or returned + lost != checkout.quantity:
            lent = f"{fmt_qty(checkout.quantity)} {item.unit or 'item(s)'}"
            raise InvalidOperation(f"Returned plus lost must equal the {lent} lent.")

        if item.kind == Kind.ASSET:
            if item.status == Status.CHECKED_OUT:
                item.status = Status.MISSING if lost else Status.AVAILABLE
            if condition_in:
                item.condition = condition_in
            item.last_seen_at = timezone.now() if not lost else item.last_seen_at
            item._change_reason = "Reported lost by borrower" if lost else "Returned"
            item.save()
        elif item.kind == Kind.STOCK and returned > 0:
            _put_back(checkout, item, returned, by)

        checkout.returned_at = timezone.now()
        checkout.returned_by = by
        checkout.returned_quantity = returned
        checkout.lost_quantity = lost
        checkout.condition_in = condition_in if item.kind == Kind.ASSET else ""
        checkout.return_note = note
        checkout.save()
        return checkout


def _put_back(checkout, item, quantity, by):
    """Return lent stock to the lots its LEND movements came from."""
    remaining = quantity
    for movement in checkout.movements.filter(reason=Reason.LEND).order_by("pk"):
        if remaining == 0:
            break
        if movement.lot is None:
            continue
        amount = min(-movement.delta, remaining)
        lot = StockLot.objects.select_for_update().get(pk=movement.lot_id)
        lot.quantity += amount
        lot.save()
        _move(item, lot, amount, Reason.RETURN, by, checkout=checkout)
        remaining -= amount
    if remaining > 0:
        # The original lot was deleted; start a fresh one.
        lot = StockLot.objects.create(item=item, quantity=remaining, lot_number="returned")
        _move(item, lot, remaining, Reason.RETURN, by, checkout=checkout)
