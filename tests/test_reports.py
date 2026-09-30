from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from circulation.services import checkout_item
from inventory.services import dispose_item
from reports import queries
from reports.views import REPORTS

pytestmark = pytest.mark.django_db
TODAY = timezone.localdate()


def test_expiring_window(it, users, helpers):
    staff = users["it_staff"]
    item = helpers.stock(
        it,
        staff,
        lots=[
            (1, TODAY - timedelta(days=3)),  # expired: included
            (1, TODAY + timedelta(days=30)),  # edge of window: included
            (1, TODAY + timedelta(days=31)),  # outside window
            (1, None),  # no expiry
        ],
    )
    helpers.stock(it, staff, lots=[(1, TODAY + timedelta(days=5))], name="empty")
    empty_lot = item.lots.model.objects.get(item__name="empty")
    empty_lot.quantity = 0
    empty_lot.save()
    dates = [lot.expiry_date for lot in queries.expiring_lots(staff, TODAY, 30)]
    assert dates == [TODAY - timedelta(days=3), TODAY + timedelta(days=30)]


def test_expiring_excludes_disposed_and_other_departments(it, sci, users, helpers):
    staff = users["it_staff"]
    item = helpers.stock(it, staff, lots=[(1, TODAY + timedelta(days=1))])
    helpers.stock(sci, users["sci_staff"], lots=[(1, TODAY + timedelta(days=1))])
    assert queries.expiring_lots(staff, TODAY, 30).count() == 1
    dispose_item(item=item, by=users["it_head"], method="expired")
    assert queries.expiring_lots(staff, TODAY, 30).count() == 0


def test_low_stock(it, users, helpers):
    staff = users["it_staff"]
    low = helpers.stock(it, staff, lots=[(5, None)], reorder_level=5, name="at level")
    helpers.stock(it, staff, lots=[(6, None)], reorder_level=5, name="above")
    none_left = helpers.stock(it, staff, lots=[], reorder_level=1, name="no lots")
    helpers.stock(it, staff, lots=[], reorder_level=None, name="no level")
    assert set(queries.low_stock(staff)) == {low, none_left}


def test_overdue_boundary(it, users, helpers):
    staff = users["it_staff"]
    late = checkout_item(
        item=helpers.item(it, name="late"),
        by=staff,
        person=helpers.person("S1"),
        due_on=TODAY - timedelta(days=1),
    )
    checkout_item(item=helpers.item(it, name="today"), by=staff, person=helpers.person("S2"), due_on=TODAY)
    assert list(queries.overdue_checkouts(staff, TODAY)) == [late]


def test_not_seen(it, users, helpers):
    staff = users["it_staff"]
    old = helpers.item(it, name="old")
    old.last_seen_at = timezone.now() - timedelta(days=400)
    old.save()
    recent = helpers.item(it, name="recent")
    recent.last_seen_at = timezone.now()
    recent.save()
    assert list(queries.not_seen(staff, TODAY, 365)) == [old]


@pytest.mark.parametrize("slug", list(REPORTS))
def test_every_report_renders_and_exports(client, users, it, helpers, slug):
    helpers.item(it, name="thing")
    client.force_login(users["it_head"])
    url = reverse("reports:detail", args=[slug])
    assert client.get(url).status_code == 200
    for fmt in ("csv", "xlsx"):
        response = client.get(url, {"format": fmt})
        assert response.status_code == 200
        assert "attachment" in response["Content-Disposition"]
