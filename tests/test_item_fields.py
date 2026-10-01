"""MAC ID on assets, the simplified add-item form, and back-dated loans in the loan import."""

from datetime import timedelta

import pytest
from django.urls import reverse
from django.utils import timezone

from circulation.models import Checkout
from core.dataio.importers import CheckoutImporter, ItemImporter
from inventory.models import Item, Kind, normalize_mac

from .test_import import plan, write_csv

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("3c:22:fb:1a:2b:4c", "3C:22:FB:1A:2B:4C"),
        ("3C-22-FB-1A-2B-4C", "3C:22:FB:1A:2B:4C"),
        ("3c22.fb1a.2b4c", "3C:22:FB:1A:2B:4C"),
        ("3C22FB1A2B4C", "3C:22:FB:1A:2B:4C"),
        ("3C:22:FB:1A:2B", None),
        ("not a mac", None),
    ],
)
def test_normalize_mac(raw, expected):
    assert normalize_mac(raw) == expected


def test_add_asset_form_has_mac_id_and_no_dropped_fields(client, it, users, helpers):
    category = helpers.category(it, "Laptops")
    client.force_login(users["it_staff"])
    url = reverse("inventory:item_create", args=[Kind.ASSET])
    page = client.get(url).content.decode()
    assert 'name="mac_address"' in page and "MAC ID" in page
    for gone in ("funding_source", "warranty_until", "next_service_due"):
        assert f'name="{gone}"' not in page

    response = client.post(
        url,
        {
            "department": it.pk,
            "category": category.pk,
            "name": "Dell 7450",
            "mac_address": "f4-a8-0d-62-91-07",
        },
    )
    assert response.status_code == 302
    item = Item.objects.get(name="Dell 7450")
    assert item.mac_address == "F4:A8:0D:62:91:07"
    assert "F4:A8:0D:62:91:07" in client.get(item.get_absolute_url()).content.decode()


def test_invalid_mac_is_rejected(client, it, users, helpers):
    category = helpers.category(it, "Laptops")
    client.force_login(users["it_staff"])
    response = client.post(
        reverse("inventory:item_create", args=[Kind.ASSET]),
        {"department": it.pk, "category": category.pk, "name": "Dell 7450", "mac_address": "12:34"},
    )
    assert response.status_code == 200
    assert "Enter 12 hex digits" in response.content.decode()
    assert not Item.objects.filter(name="Dell 7450").exists()


def test_scan_and_search_by_mac(client, it, users, helpers):
    item = helpers.item(it, mac_address="3C:22:FB:1A:2B:4C")
    client.force_login(users["it_staff"])
    response = client.get(reverse("scan"), {"q": "3c-22-fb-1a-2b-4c"})
    assert response.status_code == 302 and response["Location"] == item.get_absolute_url()
    assert list(Item.objects.search("3c22fb")) == [item]


def test_item_import_reads_mac_address(tmp_path, it, users, helpers):
    helpers.category(it, "Laptops")
    path = write_csv(
        tmp_path,
        [
            ["department", "category", "name", "mac_address"],
            ["IT", "Laptops", "HP 840", "3c22fb1a2b4c"],
            ["IT", "Laptops", "HP 850", "nope"],
        ],
    )
    results = plan(ItemImporter(users["it_head"]), path)
    assert results[0].action == "create"
    assert results[1].action == "error"
    path = write_csv(
        tmp_path,
        [["department", "category", "name", "mac_address"], ["IT", "Laptops", "HP 840", "3c22fb1a2b4c"]],
    )
    importer = ItemImporter(users["it_head"])
    importer.apply(plan(importer, path))
    assert Item.objects.get(name="HP 840").mac_address == "3C:22:FB:1A:2B:4C"


def test_loan_import_with_past_lend_date(tmp_path, it, users, helpers):
    item = helpers.item(it, category=helpers.category(it, "Chromebooks", default_loan_days=14))
    helpers.person("S1")
    lent = timezone.localdate() - timedelta(days=30)
    path = write_csv(tmp_path, [["tag", "borrower_id", "lent_on"], [item.tag, "S1", lent.isoformat()]])
    importer = CheckoutImporter(users["it_staff"])
    results = plan(importer, path)
    assert "lent" in results[0].changes[0]
    importer.apply(results)
    loan = Checkout.objects.get(item=item)
    assert timezone.localtime(loan.checked_out_at).date() == lent
    assert loan.due_on == lent + timedelta(days=14)  # due counts from the lend date, so it's overdue now
    assert loan.is_overdue(timezone.localdate())


def test_loan_import_without_lend_date_starts_today(tmp_path, it, users, helpers):
    item = helpers.item(it)
    helpers.person("S1")
    path = write_csv(tmp_path, [["tag", "borrower_id", "lent_on"], [item.tag, "S1", ""]])
    importer = CheckoutImporter(users["it_staff"])
    importer.apply(plan(importer, path))
    loan = Checkout.objects.get(item=item)
    assert timezone.now() - loan.checked_out_at < timedelta(minutes=1)


@pytest.mark.parametrize(
    "lent_days,due_days,message",
    [(1, None, "in the future"), (-5, -10, "before the lend date")],
)
def test_loan_import_rejects_bad_lend_dates(tmp_path, it, users, helpers, lent_days, due_days, message):
    item = helpers.item(it)
    helpers.person("S1")
    today = timezone.localdate()
    due = (today + timedelta(days=due_days)).isoformat() if due_days is not None else ""
    lent = (today + timedelta(days=lent_days)).isoformat()
    path = write_csv(tmp_path, [["tag", "borrower_id", "lent_on", "due_on"], [item.tag, "S1", lent, due]])
    results = plan(CheckoutImporter(users["it_staff"]), path)
    assert results[0].action == "error"
    assert message in " ".join(results[0].errors)
