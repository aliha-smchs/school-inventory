import pytest
import segno
from django.urls import reverse

from core.scan import extract_tag
from inventory.templatetags.inventory_tags import qr_svg

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize(
    "code,tag",
    [
        ("it-00042", "IT-00042"),
        ("  IT-00042 ", "IT-00042"),
        ("http://inventory/t/IT-00042", "IT-00042"),
        ("http://192.168.1.5:8000/t/sci-00001/", "SCI-00001"),
    ],
)
def test_extract_tag(code, tag):
    assert extract_tag(code) == tag


def test_tag_redirect_is_case_insensitive_with_or_without_slash(client, users, it, helpers):
    item = helpers.item(it)
    client.force_login(users["it_staff"])
    for path in [f"/t/{item.tag.lower()}", f"/t/{item.tag}/"]:
        response = client.get(path)
        assert response.status_code == 302 and response["Location"] == item.get_absolute_url()


def test_qr_login_round_trip(client, users, it, helpers):
    item = helpers.item(it)
    response = client.get(f"/t/{item.tag}")
    assert response.status_code == 302 and "/login/?next=/t/" in response["Location"]


def test_scan_resolves_url_tag_serial_and_student(client, users, it, helpers):
    item = helpers.item(it, serial_number="ABC123")
    person = helpers.person("S555")
    client.force_login(users["it_staff"])
    scan = reverse("scan")
    assert client.get(scan, {"q": f"http://whatever/t/{item.tag}"})["Location"] == item.get_absolute_url()
    assert client.get(scan, {"q": item.tag.lower()})["Location"] == item.get_absolute_url()
    assert client.get(scan, {"q": "abc123"})["Location"] == item.get_absolute_url()
    assert client.get(scan, {"q": "S555"})["Location"] == person.get_absolute_url()
    assert client.get(scan, {"q": "something else"})["Location"].startswith(reverse("inventory:item_list"))


def test_qr_encodes_site_url_not_request_host(it, helpers, settings):
    settings.SITE_URL = "http://inventory.school.lan"
    item = helpers.item(it)
    assert item.qr_url == f"http://inventory.school.lan/t/{item.tag}"
    svg = qr_svg(item)
    assert (
        svg.startswith("<svg")
        and segno.make(item.qr_url, error="m").svg_inline(scale=4, border=1, omitsize=True, svgclass="qr")
        == svg
    )


def test_label_sheet_and_mark_printed(client, users, it, helpers):
    items = [helpers.item(it, name=f"Item {n}") for n in range(3)]
    client.force_login(users["it_staff"])
    url = reverse("inventory:labels") + "?preset=l7651&skip=2"
    body = client.get(url).content.decode()
    assert body.count('class="label"') == 65  # one full sheet
    assert all(i.tag in body for i in items)
    client.post(url)
    items[0].refresh_from_db()
    assert items[0].label_printed_at is not None
