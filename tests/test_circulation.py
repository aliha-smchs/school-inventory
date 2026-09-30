from decimal import Decimal

import pytest
from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.urls import reverse

from circulation.models import Checkout
from circulation.services import checkout_item, return_checkout
from inventory.models import Kind, Status
from inventory.services import (
    AlreadyReturned,
    InsufficientStock,
    InvalidOperation,
    NoSeatsAvailable,
    NotAvailable,
    dispose_item,
    open_maintenance,
)

pytestmark = pytest.mark.django_db


@pytest.fixture
def staff(users):
    return users["it_staff"]


def test_checkout_available_asset(it, staff, helpers):
    item = helpers.item(it)
    person = helpers.person()
    loan = checkout_item(item=item, by=staff, person=person)
    item.refresh_from_db()
    assert item.status == Status.CHECKED_OUT
    assert loan.is_open and loan.borrower == person


def test_cannot_check_out_twice(it, staff, helpers):
    item = helpers.item(it)
    checkout_item(item=item, by=staff, person=helpers.person("S1"))
    with pytest.raises(NotAvailable):
        checkout_item(item=item, by=staff, person=helpers.person("S2"))
    assert Checkout.objects.filter(item=item).count() == 1


@pytest.mark.parametrize("prepare", ["repair", "missing", "disposed"])
def test_unavailable_assets_cannot_be_checked_out(it, users, helpers, prepare):
    item = helpers.item(it)
    head = users["it_head"]
    if prepare == "repair":
        open_maintenance(item=item, by=head, problem="broken")
    elif prepare == "missing":
        item.status = Status.MISSING
        item.save()
    else:
        dispose_item(item=item, by=head, method="e-waste")
    with pytest.raises(NotAvailable):
        checkout_item(item=item, by=head, person=helpers.person())


def test_return_twice_fails(it, staff, helpers):
    loan = checkout_item(item=helpers.item(it), by=staff, person=helpers.person())
    return_checkout(checkout=loan, by=staff)
    with pytest.raises(AlreadyReturned):
        return_checkout(checkout=loan, by=staff)


def test_return_makes_asset_available_and_records_condition(it, staff, helpers):
    item = helpers.item(it, condition="good")
    loan = checkout_item(item=item, by=staff, person=helpers.person())
    return_checkout(checkout=loan, by=staff, condition_in="fair")
    item.refresh_from_db()
    assert item.status == Status.AVAILABLE and item.condition == "fair"


def test_lost_asset_becomes_missing(it, staff, helpers):
    item = helpers.item(it)
    loan = checkout_item(item=item, by=staff, person=helpers.person())
    return_checkout(checkout=loan, by=staff, lost_quantity=1)
    item.refresh_from_db()
    assert item.status == Status.MISSING


def test_exactly_one_borrower(it, staff, helpers, room):
    item = helpers.item(it)
    with pytest.raises(InvalidOperation):
        checkout_item(item=item, by=staff)
    with pytest.raises(InvalidOperation):
        checkout_item(item=item, by=staff, person=helpers.person(), location=room)


def test_db_constraint_exactly_one_borrower(it, helpers, room):
    item = helpers.item(it)
    with pytest.raises(IntegrityError), transaction.atomic():
        Checkout.objects.create(item=item, person=helpers.person(), location=room)
    with pytest.raises(IntegrityError), transaction.atomic():
        Checkout.objects.create(item=item)


def test_checkout_to_location(it, staff, helpers, room):
    loan = checkout_item(item=helpers.item(it), by=staff, location=room)
    assert loan.borrower == room


def test_licence_seat_limit(it, staff, helpers):
    licence = helpers.item(it, kind=Kind.LICENSE, seat_count=2)
    first = checkout_item(item=licence, by=staff, person=helpers.person("S1"))
    checkout_item(item=licence, by=staff, person=helpers.person("S2"))
    with pytest.raises(NoSeatsAvailable):
        checkout_item(item=licence, by=staff, person=helpers.person("S3"))
    return_checkout(checkout=first, by=staff)
    checkout_item(item=licence, by=staff, person=helpers.person("S4"))
    assert licence.seats_used() == 2


def test_unlimited_licence(it, staff, helpers):
    licence = helpers.item(it, kind=Kind.LICENSE, seat_count=None)
    for n in range(5):
        checkout_item(item=licence, by=staff, person=helpers.person(f"S{n}"))
    assert licence.seats_used() == 5


def test_stock_lending_and_partial_loss(it, staff, helpers):
    uniforms = helpers.stock(it, staff, lots=[(10, None)])
    loan = checkout_item(item=uniforms, by=staff, person=helpers.person(), quantity=4)
    assert uniforms.current_on_hand() == 6
    return_checkout(checkout=loan, by=staff, returned_quantity=3, lost_quantity=1)
    assert uniforms.current_on_hand() == 9
    loan.refresh_from_db()
    assert loan.lost_quantity == 1 and loan.returned_quantity == 3


def test_stock_lending_more_than_on_hand(it, staff, helpers):
    balls = helpers.stock(it, staff, lots=[(3, None)])
    with pytest.raises(InsufficientStock):
        checkout_item(item=balls, by=staff, person=helpers.person(), quantity=5)
    assert not Checkout.objects.exists()  # rolled back
    assert balls.current_on_hand() == 3


def test_return_quantities_must_add_up(it, staff, helpers):
    stock = helpers.stock(it, staff, lots=[(10, None)])
    loan = checkout_item(item=stock, by=staff, person=helpers.person(), quantity=4)
    with pytest.raises(InvalidOperation):
        return_checkout(checkout=loan, by=staff, returned_quantity=2, lost_quantity=1)


def test_not_loanable_category(it, staff, helpers):
    category = helpers.category(it, "Servers", loanable=False)
    item = helpers.item(it, category=category)
    with pytest.raises(InvalidOperation):
        checkout_item(item=item, by=staff, person=helpers.person())


def test_inactive_person_cannot_borrow(it, staff, helpers):
    person = helpers.person(is_active=False)
    with pytest.raises(InvalidOperation):
        checkout_item(item=helpers.item(it), by=staff, person=person)


def test_services_check_roles(it, users, helpers):
    item = helpers.item(it)
    with pytest.raises(PermissionDenied):
        checkout_item(item=item, by=users["it_viewer"], person=helpers.person())
    with pytest.raises(PermissionDenied):
        checkout_item(item=item, by=users["sci_staff"], person=helpers.person("S2"))


def test_disposing_requires_returned_loans(it, users, helpers):
    item = helpers.item(it)
    checkout_item(item=item, by=users["it_head"], person=helpers.person())
    with pytest.raises(InvalidOperation):
        dispose_item(item=item, by=users["it_head"], method="lost")


def test_checkout_view_flow(client, it, staff, helpers):
    item = helpers.item(it)
    person = helpers.person()
    client.force_login(staff)
    url = reverse("circulation:checkout_create", args=[item.pk])
    assert client.get(url).status_code == 200
    response = client.post(url, {"borrower_type": "person", "person": person.pk, "due_on": ""})
    assert response.status_code == 302
    item.refresh_from_db()
    assert item.status == Status.CHECKED_OUT
    # Second attempt shows an error instead of creating a loan.
    response = client.post(url, {"borrower_type": "person", "person": person.pk})
    assert response.status_code == 200 and "not available" in response.content.decode()
    loan = Checkout.objects.get()
    response = client.post(reverse("circulation:checkout_return", args=[loan.pk]), {"note": "ok"})
    assert response.status_code == 302
    item.refresh_from_db()
    assert item.status == Status.AVAILABLE


def test_checkout_redirect_ignores_external_next(client, it, staff, helpers):
    item = helpers.item(it)
    client.force_login(staff)
    response = client.post(
        reverse("circulation:checkout_create", args=[item.pk]),
        {"borrower_type": "person", "person": helpers.person().pk, "next": "https://evil.example/"},
    )
    assert response["Location"] == item.get_absolute_url()


def test_person_search_exact_id_first(client, staff, helpers):
    helpers.person("S100", first_name="Ann", last_name="S1000 fan")
    exact = helpers.person("S1000", first_name="Bob", last_name="Exact")
    client.force_login(staff)
    body = client.get(reverse("circulation:person_search"), {"q": "S1000"}).content.decode()
    assert f'value="{exact.pk}" checked' in body


def test_overdue_queryset(it, staff, helpers):
    from datetime import timedelta

    from django.utils import timezone

    today = timezone.localdate()
    late = checkout_item(
        item=helpers.item(it, name="a"),
        by=staff,
        person=helpers.person("S1"),
        due_on=today - timedelta(days=1),
    )
    checkout_item(item=helpers.item(it, name="b"), by=staff, person=helpers.person("S2"), due_on=today)
    checkout_item(item=helpers.item(it, name="c"), by=staff, person=helpers.person("S3"))
    assert list(Checkout.objects.overdue(today)) == [late]
    assert Decimal(late.quantity) == 1


def test_checkout_form_preselects_person_from_their_page(client, it, users, helpers):
    item = helpers.item(it)
    person = helpers.person("S77", first_name="Dana", last_name="Diaz")
    client.force_login(users["it_staff"])
    body = client.get(f"/items/{item.pk}/checkout/", {"person": person.pk}).content.decode()
    assert f'value="{person.pk}" checked' in body
    assert "<strong>Dana Diaz</strong>" in body
