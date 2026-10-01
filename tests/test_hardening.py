"""Fixes from the security review: input limits, bad input that used to crash, lockouts."""

import os
import time
import zipfile
from decimal import Decimal

import pytest
from axes.utils import reset
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from openpyxl import Workbook

from core.dataio.importers import RowError, parse_decimal
from core.dataio.tabular import TableError, read_table
from inventory.models import Item
from inventory.services import InvalidOperation, open_maintenance, to_quantity
from stocktake.services import find_line_for_code, start_stocktake

pytestmark = pytest.mark.django_db


# SQLite stores any number, but one too big for its column crashes every page that reads it.


@pytest.mark.parametrize("value", ["1E+20", "1000000000", "0.0001", "Infinity", "NaN"])
def test_to_quantity_refuses_what_the_column_cannot_hold(value):
    with pytest.raises(InvalidOperation):
        to_quantity(value)


def test_huge_stock_delivery_is_refused(client, users, it, helpers):
    item = helpers.stock(it, users["it_staff"])
    client.force_login(users["it_staff"])
    response = client.post(reverse("inventory:stock_receive", args=[item.pk]), {"quantity": "1E+20"})
    assert response.status_code == 200 and "digits" in response.content.decode()
    assert item.current_on_hand() == 10
    assert client.get(item.get_absolute_url()).status_code == 200
    assert client.get(reverse("dashboard")).status_code == 200


def test_huge_repair_cost_is_refused(client, users, it, helpers):
    record = open_maintenance(item=helpers.item(it), by=users["it_staff"], problem="Broken")
    client.force_login(users["it_staff"])
    url = reverse("inventory:maintenance_detail", args=[record.pk])
    client.post(url, {"action": "update", "status": record.status, "cost": "1E+15"})
    record.refresh_from_db()
    assert record.cost is None
    assert client.get(url).status_code == 200


def test_huge_stocktake_count_is_refused(client, users, it, helpers):
    stock = helpers.stock(it, users["it_staff"])
    stocktake = start_stocktake(department=it, by=users["it_head"], title="Count")
    line = stocktake.lines.get(item=stock)
    client.force_login(users["it_staff"])
    url = reverse("stocktake:line_count", args=[stocktake.pk, line.pk])
    client.post(url, {"counted_quantity": "1E+30"})
    line.refresh_from_db()
    assert line.counted_quantity is None
    assert client.get(reverse("stocktake:detail", args=[stocktake.pk])).status_code == 200

    client.post(url, {"counted_quantity": "7", "found_location": "abc"})
    line.refresh_from_db()
    assert line.counted_quantity == 7 and line.found_location is None


def test_import_refuses_numbers_too_large_for_their_column():
    cost = Item._meta.get_field("purchase_cost")
    with pytest.raises(RowError):
        parse_decimal("100000000000", field=cost)
    assert parse_decimal("1,250.50", field=cost) == Decimal("1250.50")


# Bad input that used to be a server error


def test_non_numeric_ids_are_not_server_errors(client, users, it, helpers):
    item = helpers.item(it)
    client.force_login(users["it_staff"])
    for url in [
        reverse("circulation:checkout_list") + "?department=abc",
        reverse("inventory:item_create", args=["asset"]) + "?copy=abc",
        reverse("inventory:spec_fields") + "?category=abc",
        reverse("circulation:checkout_create", args=[item.pk]) + "?person=abc",
        reverse("circulation:lend_lookup") + "?person=abc&tag=x",
    ]:
        assert client.get(url).status_code < 500, url


def test_broken_excel_file_is_a_clean_error(tmp_path):
    good, bad = tmp_path / "good.xlsx", tmp_path / "bad.xlsx"
    workbook = Workbook()
    workbook.active.append(["name"])
    workbook.save(good)
    with zipfile.ZipFile(good) as source, zipfile.ZipFile(bad, "w") as target:
        for entry in source.infolist():
            data = source.read(entry)
            if "worksheets/" in entry.filename:
                data = data[: data.index(b"<sheetData>") + 20]  # cut off mid-row: fails only while reading
            target.writestr(entry, data)
    with pytest.raises(TableError):
        read_table(bad)


def test_loans_export_filename_only_uses_known_views(client, users):
    client.force_login(users["it_staff"])
    response = client.get(reverse("circulation:checkout_list"), {"format": "csv", "show": 'x.cmd"; q="'})
    assert "x.cmd" not in response["Content-Disposition"]
    assert "loans-open" in response["Content-Disposition"]


# Other departments and uploads


def test_stocktake_serial_scan_does_not_reveal_another_departments_tag(users, it, sci, helpers):
    theirs = helpers.item(sci, serial_number="SN-123")
    helpers.item(it)
    stocktake = start_stocktake(department=it, by=users["it_head"], title="Count")
    with pytest.raises(InvalidOperation, match="another department") as error:
        find_line_for_code(stocktake=stocktake, by=users["it_staff"], code="SN-123")
    assert theirs.tag not in str(error.value)


def test_oversized_attachment_is_refused(client, users, it, helpers, monkeypatch):
    monkeypatch.setattr("inventory.forms.MAX_ATTACHMENT_BYTES", 10)
    item = helpers.item(it)
    client.force_login(users["it_staff"])
    upload = SimpleUploadedFile("big.pdf", b"x" * 11, content_type="application/pdf")
    client.post(
        reverse("inventory:attachment_new", args=[item.pk]), {"file": upload, "kind": "other", "title": "Big"}
    )
    assert not item.attachments.exists()


def test_import_upload_limits_size_and_purges_unconfirmed_files(client, users, settings, monkeypatch):
    settings.IMPORT_DIR.mkdir(parents=True)
    stale = settings.IMPORT_DIR / "stale.csv"
    stale.write_text("first_name,last_name\n")
    two_days_ago = time.time() - 2 * 24 * 60 * 60
    os.utime(stale, (two_days_ago, two_days_ago))
    client.force_login(users["it_head"])
    url = reverse("dataio:upload", args=["people"])

    monkeypatch.setattr("core.dataio.views.MAX_IMPORT_BYTES", 10)
    client.post(url, {"file": SimpleUploadedFile("people.csv", b"first_name,last_name\nA,B\n")})
    assert list(settings.IMPORT_DIR.iterdir()) == [stale]

    monkeypatch.setattr("core.dataio.views.MAX_IMPORT_BYTES", 1024)
    client.post(url, {"file": SimpleUploadedFile("people.csv", b"first_name,last_name\nA,B\n")})
    remaining = list(settings.IMPORT_DIR.iterdir())
    assert stale not in remaining and len(remaining) == 1


# Login


def test_login_locks_after_repeated_wrong_passwords(client, users):
    url = reverse("login")
    for _ in range(5):
        client.post(url, {"username": "it_staff", "password": "wrong"})
    response = client.post(url, {"username": "it_staff", "password": "pw-for-tests-only"})
    assert response.status_code == 429 and "_auth_user_id" not in client.session

    assert client.post(url, {"username": "it_head", "password": "pw-for-tests-only"}).status_code == 302
    client.logout()
    reset(username="it_staff")
    assert client.post(url, {"username": "it_staff", "password": "pw-for-tests-only"}).status_code == 302
