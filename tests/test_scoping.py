"""Department scoping: nobody sees or changes another department's data."""

import pytest
from django.urls import URLPattern, URLResolver, get_resolver, reverse

from accounts.models import Role
from circulation.models import Checkout
from circulation.services import checkout_item
from inventory.models import Attachment, Item, Kind, MaintenanceRecord, StockLot
from inventory.services import open_maintenance
from stocktake.services import start_stocktake

pytestmark = pytest.mark.django_db


def test_for_user_superuser_sees_everything(users, it, sci, helpers):
    helpers.item(it)
    helpers.item(sci)
    assert Item.objects.for_user(users["admin"]).count() == 2


def test_for_user_member_sees_only_own_department(users, it, sci, helpers):
    mine = helpers.item(it)
    helpers.item(sci)
    assert list(Item.objects.for_user(users["it_staff"])) == [mine]


def test_for_user_multi_department_union(users, it, sci, helpers):
    helpers.item(it)
    helpers.item(sci)
    assert Item.objects.for_user(users["both"]).count() == 2


def test_for_user_no_memberships_sees_nothing(users, it, helpers):
    helpers.item(it)
    assert Item.objects.for_user(users["nobody"]).count() == 0


def test_role_threshold(users, it, sci, helpers):
    helpers.item(it)
    helpers.item(sci)
    # "both" is STAFF in IT but only VIEWER in Science.
    assert {i.department for i in Item.objects.for_user(users["both"], Role.STAFF)} == {it}
    assert Item.objects.for_user(users["it_viewer"], Role.STAFF).count() == 0


def test_inactive_department_is_hidden(users, it, helpers):
    helpers.item(it)
    it.is_active = False
    it.save()
    users["it_staff"].clear_role_cache()
    assert Item.objects.for_user(users["it_staff"]).count() == 0


def test_related_models_scope_through_item(users, it, sci, helpers, room):
    sci_item = helpers.stock(sci, users["admin"])
    sci_asset = helpers.item(sci)
    person = helpers.person()
    checkout_item(item=sci_asset, by=users["admin"], person=person)
    open_maintenance(item=helpers.item(sci, name="broken"), by=users["admin"], problem="x")
    user = users["it_staff"]
    assert StockLot.objects.filter(item=sci_item).for_user(user).count() == 0
    assert Checkout.objects.for_user(user).count() == 0
    assert MaintenanceRecord.objects.for_user(user).count() == 0
    assert Checkout.objects.for_user(users["sci_staff"]).count() == 1


# ---------------------------------------------------------------------------
# View matrix: every URL with an object id returns 404 for another department.
# ---------------------------------------------------------------------------


@pytest.fixture
def sci_objects(users, sci, helpers, room, tmp_path):
    admin = users["admin"]
    asset = helpers.item(sci, name="Microscope")
    stock = helpers.stock(sci, admin)
    lot = stock.lots.first()
    person = helpers.person()
    loan = checkout_item(item=asset, by=admin, person=person)
    repair = open_maintenance(item=helpers.item(sci, name="Broken scope"), by=admin, problem="cracked lens")
    attachment = Attachment.objects.create(item=asset, file="attachments/x/y/sds.pdf", title="SDS")
    stocktake = start_stocktake(department=sci, by=admin, title="Count")
    line = stocktake.lines.first()
    return {
        "asset": asset,
        "stock": stock,
        "lot": lot,
        "loan": loan,
        "repair": repair,
        "attachment": attachment,
        "stocktake": stocktake,
        "line": line,
    }


def object_urls(o):
    a, s = o["asset"].pk, o["stock"].pk
    return {
        "inventory:item_detail": reverse("inventory:item_detail", args=[a]),
        "inventory:item_edit": reverse("inventory:item_edit", args=[a]),
        "inventory:item_history": reverse("inventory:item_history", args=[a]),
        "inventory:item_dispose": reverse("inventory:item_dispose", args=[a]),
        "inventory:item_seen": reverse("inventory:item_seen", args=[a]),
        "inventory:stock_receive": reverse("inventory:stock_receive", args=[s]),
        "inventory:stock_use": reverse("inventory:stock_use", args=[s]),
        "inventory:lot_adjust": reverse("inventory:lot_adjust", args=[s, o["lot"].pk]),
        "inventory:lot_write_off": reverse("inventory:lot_write_off", args=[s, o["lot"].pk]),
        "inventory:maintenance_new": reverse("inventory:maintenance_new", args=[a]),
        "inventory:attachment_new": reverse("inventory:attachment_new", args=[a]),
        "inventory:maintenance_detail": reverse("inventory:maintenance_detail", args=[o["repair"].pk]),
        "inventory:attachment_download": reverse("inventory:attachment_download", args=[o["attachment"].pk]),
        "inventory:attachment_delete": reverse("inventory:attachment_delete", args=[o["attachment"].pk]),
        "circulation:checkout_create": reverse("circulation:checkout_create", args=[a]),
        "circulation:checkout_return": reverse("circulation:checkout_return", args=[o["loan"].pk]),
        "stocktake:detail": reverse("stocktake:detail", args=[o["stocktake"].pk]),
        "stocktake:scan": reverse("stocktake:scan", args=[o["stocktake"].pk]),
        "stocktake:line_count": reverse("stocktake:line_count", args=[o["stocktake"].pk, o["line"].pk]),
        "stocktake:close": reverse("stocktake:close", args=[o["stocktake"].pk]),
    }


# URL names with an object parameter that are deliberately not department-scoped.
NOT_DEPARTMENT_SCOPED = {
    "tag_redirect",  # resolves a tag; out-of-scope tags show only the owning department's name
    "circulation:person_detail",  # borrowers are school-wide (staff-only; tested separately)
    "circulation:person_edit",
    "dataio:upload",  # keyed by importer name, not an object
    "dataio:sample",
    "dataio:preview",
    "reports:detail",
    "inventory:item_create",  # keyed by kind
}


def _object_url_names():
    names = set()

    def walk(patterns, namespace=""):
        for p in patterns:
            if isinstance(p, URLResolver):
                ns = p.namespace or ""
                walk(p.url_patterns, f"{namespace}{ns}:" if ns else namespace)
            elif isinstance(p, URLPattern) and p.name and p.pattern.regex.groups:
                names.add(f"{namespace}{p.name}")

    walk(get_resolver().url_patterns)
    return {n for n in names if not n.startswith("admin:")}


def test_guard_every_object_url_is_in_the_matrix(sci_objects):
    """A new view with an <id> in its URL must be added to the scoping matrix (or the exemption list)."""
    covered = set(object_urls(sci_objects)) | NOT_DEPARTMENT_SCOPED
    missing = _object_url_names() - covered
    assert not missing, f"Add these URLs to test_scoping.object_urls: {sorted(missing)}"


@pytest.mark.parametrize("method", ["get", "post"])
def test_other_department_objects_are_404(client, users, sci_objects, method):
    client.force_login(users["it_head"])
    for name, url in object_urls(sci_objects).items():
        response = getattr(client, method)(url)
        assert response.status_code in (404, 405), f"{method.upper()} {name} gave {response.status_code}"


def test_viewer_cannot_change_anything(client, users, sci_objects, sci):
    from accounts.models import Membership

    viewer = users["it_viewer"]
    Membership.objects.create(user=viewer, department=sci, role=Role.VIEWER)
    client.force_login(viewer)
    urls = object_urls(sci_objects)
    assert client.get(urls["inventory:item_detail"]).status_code == 200
    for name in [
        "inventory:item_edit",
        "inventory:item_dispose",
        "inventory:stock_use",
        "inventory:item_seen",
        "circulation:checkout_create",
        "circulation:checkout_return",
        "stocktake:close",
    ]:
        assert client.post(urls[name]).status_code == 403, name


def test_staff_cannot_do_head_only_actions(client, users, sci_objects):
    client.force_login(users["sci_staff"])
    urls = object_urls(sci_objects)
    assert client.get(urls["inventory:item_edit"]).status_code == 200
    for name in ["inventory:item_dispose", "inventory:lot_write_off", "stocktake:close"]:
        assert client.post(urls[name]).status_code == 403, name


def test_lists_and_exports_do_not_leak(client, users, it, sci, helpers):
    helpers.item(it, name="IT laptop", tag="IT-1")
    helpers.item(sci, name="SCI microscope", tag="SCI-1")
    client.force_login(users["it_staff"])
    for url in [
        reverse("inventory:item_list"),
        reverse("inventory:item_export") + "?format=csv",
        reverse("dashboard"),
        reverse("inventory:labels"),
        reverse("reports:detail", args=["summary"]),
    ]:
        body = client.get(url).content.decode("utf-8", "ignore")
        assert "SCI-1" not in body and "SCI microscope" not in body, url


def test_tag_redirect_out_of_scope_does_not_show_item(client, users, sci, helpers):
    helpers.item(sci, name="Secret thing", tag="SCI-9")
    client.force_login(users["it_staff"])
    response = client.get("/t/sci-9")
    assert response.status_code == 404
    body = response.content.decode()
    assert "Secret thing" not in body and "Science" in body


def test_forged_department_on_create_is_rejected(client, users, sci, it, helpers):
    sci_category = helpers.category(sci, "Microscopes")
    client.force_login(users["it_staff"])
    response = client.post(
        reverse("inventory:item_create", args=[Kind.ASSET]),
        {"department": sci.pk, "category": sci_category.pk, "name": "Sneaky"},
    )
    assert response.status_code == 200  # form re-rendered with errors
    assert not Item.objects.filter(name="Sneaky").exists()


def test_foreign_category_is_rejected(client, users, sci, it, helpers):
    sci_category = helpers.category(sci, "Microscopes")
    client.force_login(users["it_staff"])
    client.post(
        reverse("inventory:item_create", args=[Kind.ASSET]),
        {"department": it.pk, "category": sci_category.pk, "name": "Sneaky"},
    )
    assert not Item.objects.filter(name="Sneaky").exists()


def test_people_are_hidden_from_viewers(client, users, helpers):
    person = helpers.person()
    client.force_login(users["it_viewer"])
    assert client.get(reverse("circulation:person_list")).status_code == 403
    assert client.get(reverse("circulation:person_detail", args=[person.pk])).status_code == 403
    client.force_login(users["it_staff"])
    assert client.get(reverse("circulation:person_detail", args=[person.pk])).status_code == 200


def test_login_required_everywhere(client):
    for url in ["/", "/items/", "/loans/", "/reports/", "/stocktakes/", "/t/IT-00001"]:
        response = client.get(url)
        assert response.status_code == 302 and "/login/" in response["Location"], url
