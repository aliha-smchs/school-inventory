from datetime import timedelta
from decimal import Decimal

import pytest
from django.urls import reverse
from django.utils import timezone

from circulation.services import checkout_item
from inventory.models import MaintenanceStatus, Status
from inventory.services import InvalidOperation, NotAvailable, close_maintenance, open_maintenance
from inventory.timeline import item_timeline
from stocktake.services import close_stocktake, find_line_for_code, record_count, start_stocktake

pytestmark = pytest.mark.django_db


def test_edit_through_view_records_user(client, users, it, helpers):
    item = helpers.item(it, name="Before")
    client.force_login(users["it_staff"])
    response = client.post(
        reverse("inventory:item_edit", args=[item.pk]),
        {"department": it.pk, "category": item.category_id, "name": "After", "tag": item.tag},
    )
    assert response.status_code == 302, response.content.decode()[:2000]
    record = item.history.first()
    assert record.name == "After" and record.history_user == users["it_staff"]
    events = item_timeline(item)
    assert any("Name: Before → After" in d for e in events for d in e.details)


def test_repair_workflow(users, it, helpers):
    staff = users["it_staff"]
    item = helpers.item(it)
    record = open_maintenance(item=item, by=staff, problem="Screen cracked")
    item.refresh_from_db()
    assert item.status == Status.IN_REPAIR
    with pytest.raises(NotAvailable):
        checkout_item(item=item, by=staff, person=helpers.person())
    close_maintenance(
        record=record, by=staff, outcome=MaintenanceStatus.DONE, condition="good", cost=Decimal("80")
    )
    item.refresh_from_db()
    assert item.status == Status.AVAILABLE and item.condition == "good"


def test_not_repairable_stays_out_of_service(users, it, helpers):
    staff = users["it_staff"]
    item = helpers.item(it)
    record = open_maintenance(item=item, by=staff, problem="Dead")
    close_maintenance(record=record, by=staff, outcome=MaintenanceStatus.NOT_REPAIRABLE)
    item.refresh_from_db()
    assert item.status == Status.IN_REPAIR and item.condition == "broken"


def test_cannot_repair_checked_out_asset(users, it, helpers):
    staff = users["it_staff"]
    item = helpers.item(it)
    checkout_item(item=item, by=staff, person=helpers.person())
    with pytest.raises(InvalidOperation):
        open_maintenance(item=item, by=staff, problem="x")


def test_stocktake_full_cycle(users, it, helpers, room):
    head, staff = users["it_head"], users["it_staff"]
    found = helpers.item(it, name="found")
    lost = helpers.item(it, name="lost")
    loaned = helpers.item(it, name="loaned")
    checkout_item(item=loaned, by=staff, person=helpers.person())
    stock = helpers.stock(it, staff, lots=[(10, None)])
    licence = helpers.item(it, kind="license", name="licence")

    stocktake = start_stocktake(department=it, by=head, title="Autumn count")
    assert set(stocktake.lines.values_list("item__name", flat=True)) == {
        "found",
        "lost",
        "loaned",
        stock.name,
    }
    assert licence.stocktake_lines.count() == 0

    line = find_line_for_code(stocktake=stocktake, by=staff, code=f"http://x/t/{found.tag.lower()}")
    record_count(line=line, by=staff)
    record_count(line=stocktake.lines.get(item=stock), by=staff, counted_quantity="7")

    summary = close_stocktake(stocktake=stocktake, by=head, apply_adjustments=True, mark_missing=True)
    assert summary == {"adjusted": 1, "missing": 1}
    for item in (found, lost, loaned):
        item.refresh_from_db()
    assert found.status == Status.AVAILABLE and found.last_seen_at is not None
    assert lost.status == Status.MISSING
    assert loaned.status == Status.CHECKED_OUT  # accounted for by the loan
    assert stock.current_on_hand() == 7


def test_one_open_stocktake_per_department(users, it, helpers):
    helpers.item(it)
    start_stocktake(department=it, by=users["it_head"], title="One")
    with pytest.raises(InvalidOperation):
        start_stocktake(department=it, by=users["it_head"], title="Two")


def test_stocktake_found_missing_item(users, it, helpers):
    item = helpers.item(it)
    item.status = Status.MISSING
    item.save()
    stocktake = start_stocktake(department=it, by=users["it_head"], title="Count")
    record_count(line=stocktake.lines.get(item=item), by=users["it_staff"])
    item.refresh_from_db()
    assert item.status == Status.AVAILABLE


def test_stocktake_location_scoped_adjustment(users, it, helpers, room):
    from inventory.models import Location
    from inventory.services import receive_stock

    staff = users["it_staff"]
    other = Location.objects.create(name="Room 102")
    chairs = helpers.stock(it, staff, lots=[])
    receive_stock(item=chairs, by=staff, quantity=30, location=room)
    receive_stock(item=chairs, by=staff, quantity=20, location=other)
    stocktake = start_stocktake(department=it, by=users["it_head"], title="Room 101", location=room)
    line = stocktake.lines.get(item=chairs)
    assert line.expected_quantity == 30
    record_count(line=line, by=staff, counted_quantity=27)
    close_stocktake(stocktake=stocktake, by=users["it_head"], apply_adjustments=True)
    assert chairs.lots.get(location=room).quantity == 27
    assert chairs.lots.get(location=other).quantity == 20


def test_stocktake_scan_view(client, users, it, helpers):
    item = helpers.item(it)
    stocktake = start_stocktake(department=it, by=users["it_head"], title="Count")
    client.force_login(users["it_staff"])
    response = client.post(
        reverse("stocktake:scan", args=[stocktake.pk]), {"code": item.tag}, HTTP_HX_REQUEST="true"
    )
    body = response.content.decode()
    assert "verified" in body and 'id="line-' in body and 'hx-swap-oob="true"' in body
    response = client.post(
        reverse("stocktake:scan", args=[stocktake.pk]), {"code": "NOPE-1"}, HTTP_HX_REQUEST="true"
    )
    assert "No item" in response.content.decode()


def test_timeline_merges_loans_and_changes(users, it, helpers):
    staff = users["it_staff"]
    item = helpers.item(it)
    loan = checkout_item(
        item=item, by=staff, person=helpers.person(), due_on=timezone.localdate() + timedelta(days=3)
    )
    from circulation.services import return_checkout

    return_checkout(checkout=loan, by=staff)
    kinds = [e.kind for e in item_timeline(item)]
    assert kinds.count("loan") == 2 and "change" in kinds


def test_history_hides_licence_key_from_viewers(client, users, it, helpers):
    licence = helpers.item(it, kind="license", name="Office", license_key="OLD-KEY-111")
    licence.license_key = "NEW-KEY-222"
    licence.save()
    url = reverse("inventory:item_history", args=[licence.pk])

    client.force_login(users["it_viewer"])
    body = client.get(url).content.decode()
    assert "OLD-KEY-111" not in body and "NEW-KEY-222" not in body
    assert "License key changed" in body

    client.force_login(users["it_staff"])
    body = client.get(url).content.decode()
    assert "OLD-KEY-111 → NEW-KEY-222" in body
