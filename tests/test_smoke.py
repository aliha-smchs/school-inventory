"""With the demo data loaded, every page renders for an admin and for a department member."""

import pytest
from django.core.management import call_command
from django.urls import reverse

from accounts.models import User
from circulation.models import Checkout, Person
from inventory.models import Item, MaintenanceRecord
from reports.views import REPORTS
from stocktake.services import start_stocktake

pytestmark = pytest.mark.django_db


@pytest.fixture
def demo(settings):
    settings.DEBUG = True
    call_command("seed_school", demo=True, password="demo-pass-for-tests", verbosity=0)
    settings.DEBUG = False


def pages():
    item_urls = []
    for item in Item.objects.all():
        item_urls += [
            reverse("inventory:item_detail", args=[item.pk]),
            reverse("inventory:item_edit", args=[item.pk]),
            reverse("inventory:item_history", args=[item.pk]),
        ]
        if item.is_stock:
            item_urls += [
                reverse("inventory:stock_receive", args=[item.pk]),
                reverse("inventory:stock_use", args=[item.pk]),
            ]
        if item.status == "available":
            item_urls.append(reverse("circulation:checkout_create", args=[item.pk]))
    return [
        reverse("dashboard"),
        reverse("inventory:item_list"),
        reverse("inventory:item_list") + "?status=all&flag=low_stock",
        reverse("inventory:item_create_choose"),
        *[reverse("inventory:item_create", args=[k]) for k in ("asset", "stock", "license")],
        reverse("inventory:labels"),
        reverse("circulation:checkout_list"),
        reverse("circulation:checkout_list") + "?show=overdue&group=class",
        reverse("circulation:person_list"),
        reverse("circulation:person_create"),
        *[reverse("circulation:person_detail", args=[p.pk]) for p in Person.objects.all()[:5]],
        *[reverse("circulation:checkout_return", args=[c.pk]) for c in Checkout.objects.open()],
        *[reverse("inventory:maintenance_detail", args=[m.pk]) for m in MaintenanceRecord.objects.all()],
        reverse("stocktake:list"),
        reverse("stocktake:new"),
        reverse("reports:index"),
        *[reverse("reports:detail", args=[slug]) for slug in REPORTS],
        *[reverse("dataio:upload", args=[key]) for key in ("items", "people", "checkouts")],
        reverse("password_change"),
        *item_urls,
    ]


@pytest.mark.parametrize("username", ["admin", "sci_head"])
def test_every_page_renders(client, demo, username):
    user = User.objects.get(username=username)
    stocktake = start_stocktake(
        department=user.departments.first() or Item.objects.first().department,
        by=User.objects.get(username="admin"),
        title="Smoke",
    )
    client.force_login(user)
    failures = []
    for url in pages() + [reverse("stocktake:detail", args=[stocktake.pk])]:
        response = client.get(url)
        if response.status_code not in (200, 403, 404):
            failures.append((url, response.status_code))
        if username == "admin" and response.status_code != 200:
            failures.append((url, response.status_code))
    assert not failures


def test_demo_seed_is_rerunnable(demo):
    count = Item.objects.count()
    call_command("seed_school", demo=True, force=True, verbosity=0)
    assert Item.objects.count() == count


def test_rerunning_seed_keeps_admin_edits():
    from inventory.models import Category, Location

    call_command("seed_school", verbosity=0)
    chromebooks = Category.objects.get(name="Chromebooks")
    chromebooks.default_loan_days = 180
    chromebooks.custom_fields = [{"key": "colour", "label": "Colour", "type": "text"}]
    chromebooks.save()
    reagents = Category.objects.get(name="Chemical reagents")
    reagents.default_unit = "g"
    reagents.track_expiry = False
    reagents.save()

    call_command("seed_school", verbosity=0)

    chromebooks.refresh_from_db()
    reagents.refresh_from_db()
    assert chromebooks.default_loan_days == 180
    assert chromebooks.custom_fields == [{"key": "colour", "label": "Colour", "type": "text"}]
    assert (reagents.default_unit, reagents.track_expiry) == ("g", False)
    assert Category.objects.filter(name="Chromebooks").count() == 1
    assert Location.objects.filter(name="Room 101").count() == 1


def test_if_empty_seeds_a_new_database_but_not_again():
    from accounts.models import Department
    from inventory.models import Category, Location

    call_command("seed_school", if_empty=True, verbosity=0)
    assert Department.objects.count() == 6 and Category.objects.exists()

    Category.objects.filter(name="Chromebooks").update(name="Student Chromebooks")
    Location.objects.filter(name="Room 101").update(name="Rm 101")
    it = Department.objects.get(code="IT")
    it.name = "ICT"
    it.save()

    call_command("seed_school", if_empty=True, verbosity=0)  # what the container runs on every start

    assert not Category.objects.filter(name="Chromebooks").exists()
    assert not Location.objects.filter(name="Room 101").exists()
    assert Department.objects.get(code="IT").name == "ICT"
