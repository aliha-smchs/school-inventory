from datetime import timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from django.db.models import Sum
from django.utils import timezone

from inventory.models import Reason, Status, StockLot, StockMovement
from inventory.services import (
    InsufficientStock,
    InvalidOperation,
    adjust_lot,
    consume_stock,
    dispose_item,
    receive_stock,
    write_off_lot,
)

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def lots_of(item):
    return {lot.pk: lot.quantity for lot in StockLot.objects.filter(item=item)}


def test_consuming_more_than_on_hand_changes_nothing(it, users, helpers):
    staff = users["it_staff"]
    item = helpers.stock(it, staff, lots=[(3, None), (4, TODAY + timedelta(days=30))])
    before = lots_of(item)
    with pytest.raises(InsufficientStock):
        consume_stock(item=item, by=staff, quantity=8)
    assert lots_of(item) == before
    assert not StockMovement.objects.filter(reason=Reason.USE).exists()


def test_consumes_earliest_expiry_first(it, users, helpers):
    staff = users["it_staff"]
    item = helpers.stock(
        it, staff, lots=[(10, TODAY + timedelta(days=90)), (5, TODAY + timedelta(days=10)), (7, None)]
    )
    consume_stock(item=item, by=staff, quantity=8)
    lots = {lot.expiry_date: lot.quantity for lot in item.lots.all()}
    assert lots[TODAY + timedelta(days=10)] == 0
    assert lots[TODAY + timedelta(days=90)] == 7
    assert lots[None] == 7


def test_expired_lots_are_skipped_unless_chosen(it, users, helpers):
    staff = users["it_staff"]
    item = helpers.stock(it, staff, lots=[(5, TODAY - timedelta(days=1)), (2, TODAY + timedelta(days=5))])
    with pytest.raises(InsufficientStock, match="expired"):
        consume_stock(item=item, by=staff, quantity=3)
    expired = item.lots.get(expiry_date=TODAY - timedelta(days=1))
    consume_stock(item=item, by=staff, quantity=3, lot=expired)
    expired.refresh_from_db()
    assert expired.quantity == 2


def test_db_constraint_blocks_negative_lots(it, users, helpers):
    item = helpers.stock(it, users["it_staff"], lots=[(1, None)])
    with pytest.raises(IntegrityError), transaction.atomic():
        StockLot.objects.filter(item=item).update(quantity=-1)


@pytest.mark.parametrize("quantity", [0, -1, "-0.5"])
def test_zero_or_negative_quantities_rejected(it, users, helpers, quantity):
    staff = users["it_staff"]
    item = helpers.stock(it, staff)
    with pytest.raises(InvalidOperation):
        receive_stock(item=item, by=staff, quantity=quantity)
    with pytest.raises(InvalidOperation):
        consume_stock(item=item, by=staff, quantity=quantity)


def test_movements_sum_to_on_hand(it, users, helpers, room):
    from circulation.services import checkout_item, return_checkout

    staff, head = users["it_staff"], users["it_head"]
    item = helpers.stock(it, staff, lots=[(20, None), (10, TODAY + timedelta(days=100))])
    consume_stock(item=item, by=staff, quantity=Decimal("4.5"))
    loan = checkout_item(item=item, by=staff, location=room, quantity=6)
    return_checkout(checkout=loan, by=staff, returned_quantity=5, lost_quantity=1)
    adjust_lot(lot=item.lots.first(), by=staff, new_quantity=2)
    write_off_lot(lot=item.lots.last(), by=head, quantity=1)
    total = StockMovement.objects.filter(item=item).aggregate(t=Sum("delta"))["t"]
    assert total == item.current_on_hand()


def test_receive_merges_matching_lot(it, users, helpers):
    staff = users["it_staff"]
    item = helpers.stock(it, staff, lots=[])
    receive_stock(item=item, by=staff, quantity=5, lot_number="A1")
    receive_stock(item=item, by=staff, quantity=3, lot_number="A1")
    receive_stock(item=item, by=staff, quantity=2, lot_number="B2")
    assert item.lots.count() == 2
    assert item.current_on_hand() == 10


def test_write_off_needs_head(it, users, helpers):
    from django.core.exceptions import PermissionDenied

    item = helpers.stock(it, users["it_staff"])
    with pytest.raises(PermissionDenied):
        write_off_lot(lot=item.lots.first(), by=users["it_staff"])
    write_off_lot(lot=item.lots.first(), by=users["it_head"])
    assert item.current_on_hand() == 0


def test_dispose_stock_writes_off_everything(it, users, helpers):
    item = helpers.stock(it, users["it_staff"], lots=[(4, None), (6, None)])
    dispose_item(item=item, by=users["it_head"], method="expired", note="old")
    item.refresh_from_db()
    assert item.status == Status.DISPOSED
    assert item.current_on_hand() == 0
    assert item.history.first().history_change_reason == "Disposed (expired)"
    with pytest.raises(InvalidOperation):
        receive_stock(item=item, by=users["it_staff"], quantity=1)


def test_tags_are_generated_per_department(it, sci, helpers):
    a = helpers.item(it)
    b = helpers.item(it)
    c = helpers.item(sci)
    assert (a.tag, b.tag, c.tag) == ("IT-00001", "IT-00002", "SCI-00001")


def test_tag_generation_skips_taken_tags(it, helpers):
    helpers.item(it, tag="it-00001")
    assert helpers.item(it).tag == "IT-00002"


def test_stock_views(client, it, users, helpers):
    from django.urls import reverse

    staff = users["it_staff"]
    item = helpers.stock(it, staff, lots=[(5, None)])
    client.force_login(staff)
    response = client.post(reverse("inventory:stock_use", args=[item.pk]), {"quantity": "9"})
    assert response.status_code == 200 and "Only 5" in response.content.decode()
    response = client.post(
        reverse("inventory:stock_use", args=[item.pk]), {"quantity": "2", "note": "lesson"}
    )
    assert response.status_code == 302
    response = client.post(reverse("inventory:stock_receive", args=[item.pk]), {"quantity": "10"})
    assert response.status_code == 302
    assert item.current_on_hand() == 13


def test_create_stock_item_requires_expiry_for_tracked_category(client, it, users, helpers):
    from django.urls import reverse

    from inventory.models import Item

    category = helpers.category(it, "Reagents", "stock", track_expiry=True, default_unit="mL")
    client.force_login(users["it_staff"])
    url = reverse("inventory:item_create", args=["stock"])
    data = {"department": it.pk, "category": category.pk, "name": "HCl", "stock-quantity": "100"}
    response = client.post(url, data)
    assert response.status_code == 200 and not Item.objects.filter(name="HCl").exists()
    response = client.post(url, {**data, "stock-expiry_date": "2030-01-01"})
    assert response.status_code == 302
    item = Item.objects.get(name="HCl")
    assert item.unit == "mL" and item.current_on_hand() == 100
