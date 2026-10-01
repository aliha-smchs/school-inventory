import csv
import io
from datetime import timedelta

import pytest
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone
from openpyxl import load_workbook

from circulation.models import Checkout, Person
from core.dataio.importers import CheckoutImporter, ItemImporter, PersonImporter, RowError, parse_date
from core.dataio.tabular import read_table
from inventory.models import Item, Kind, Location

pytestmark = pytest.mark.django_db


def write_csv(tmp_path, rows, name="upload.csv"):
    path = tmp_path / name
    with open(path, "w", newline="", encoding="utf-8") as handle:
        csv.writer(handle).writerows(rows)
    return path


def plan(importer, path):
    headers, rows = read_table(path)
    return importer.plan(headers, rows)


@pytest.fixture
def setup(it, sci, users, helpers):
    helpers.category(
        it, "Laptops", Kind.ASSET, custom_fields=[{"key": "ram_gb", "label": "RAM", "type": "number"}]
    )
    helpers.category(sci, "Chemical reagents", Kind.STOCK, track_expiry=True, default_unit="mL")
    Location.objects.create(name="Library")
    return users


def test_create_items_and_opening_stock(tmp_path, setup):
    path = write_csv(
        tmp_path,
        [
            [
                "tag",
                "department",
                "category",
                "name",
                "serial_number",
                "location",
                "spec:ram_gb",
                "quantity",
                "expiry_date",
            ],
            ["", "IT", "Laptops", "Dell 5440", "SN1", "Library", "16", "", ""],
            ["OLD-7", "it", "laptops", "HP 840", "SN2", "", "", "", ""],
        ],
    )
    importer = ItemImporter(setup["it_head"])
    results = plan(importer, path)
    assert [r.action for r in results] == ["create", "create"]
    importer.apply(results)
    dell = Item.objects.get(serial_number="SN1")
    assert (
        dell.tag.startswith("IT-") and dell.specs == {"ram_gb": 16} and dell.home_location.name == "Library"
    )
    assert Item.objects.filter(tag="OLD-7").exists()
    assert dell.history.first().history_change_reason == "Created by import"


def test_bad_row_reports_line_and_nothing_is_committed(tmp_path, setup):
    path = write_csv(
        tmp_path,
        [
            ["department", "category", "name", "purchase_date"],
            ["IT", "Laptops", "Good", "2024-01-05"],
            ["IT", "Nope", "Bad category", ""],
            ["IT", "Laptops", "Bad date", "someday"],
        ],
    )
    importer = ItemImporter(setup["it_head"])
    results = plan(importer, path)
    errors = {r.line: r.errors for r in results if r.errors}
    assert set(errors) == {3, 4}
    with pytest.raises(RowError):
        importer.apply(results)
    assert not Item.objects.exists()


def test_import_into_foreign_department_rejected(tmp_path, setup):
    path = write_csv(tmp_path, [["department", "category", "name"], ["SCI", "Chemical reagents", "HCl"]])
    results = plan(ItemImporter(setup["it_head"]), path)
    assert results[0].action == "error" and "can't add items" in results[0].errors[0]


def test_expiry_required_for_tracked_stock(tmp_path, setup):
    path = write_csv(
        tmp_path,
        [
            ["department", "category", "name", "quantity", "expiry_date"],
            ["SCI", "Chemical reagents", "HCl", "500", ""],
        ],
    )
    results = plan(ItemImporter(setup["sci_head"]), path)
    assert "expiry" in results[0].errors[0]


@pytest.mark.parametrize("fmt", ["csv", "xlsx"])
def test_export_then_reimport_changes_nothing(client, tmp_path, setup, helpers, it, fmt):
    item = helpers.item(
        it, name="=cmd|' /C calc'!A0", serial_number="S-1", purchase_cost="450.00", specs={"ram_gb": 8}
    )
    helpers.stock(it, setup["it_staff"], lots=[(3, None)], name="Cables", reorder_level="2.5")
    client.force_login(setup["it_head"])
    response = client.get(reverse("inventory:item_export"), {"format": fmt})
    path = tmp_path / f"export.{fmt}"
    path.write_bytes(response.content)
    results = plan(ItemImporter(setup["it_head"]), path)
    assert [r.action for r in results] == ["unchanged", "unchanged"], [r.changes or r.errors for r in results]
    item.refresh_from_db()
    assert item.name.startswith("=cmd")


def test_csv_export_escapes_formulas(client, setup, helpers, it):
    helpers.item(it, name='=HYPERLINK("http://x")')
    client.force_login(setup["it_head"])
    body = client.get(reverse("inventory:item_export"), {"format": "csv"}).content.decode("utf-8-sig")
    rows = list(csv.reader(io.StringIO(body)))
    assert rows[1][4].startswith("'=")


def test_xlsx_export_keeps_formula_text_as_text(client, setup, helpers, it):
    helpers.item(it, name="=1+1")
    client.force_login(setup["it_head"])
    content = client.get(reverse("inventory:item_export"), {"format": "xlsx"}).content
    ws = load_workbook(io.BytesIO(content)).active
    assert ws["E2"].value == "=1+1" and ws["E2"].data_type == "s"


def test_update_existing_item_by_tag(tmp_path, setup, helpers, it):
    item = helpers.item(it, name="Old name")
    path = write_csv(tmp_path, [["tag", "name", "notes"], [item.tag, "New name", "hello"]])
    importer = ItemImporter(setup["it_head"])
    results = plan(importer, path)
    assert results[0].action == "update" and "name" in results[0].changes
    importer.apply(results)
    item.refresh_from_db()
    assert (item.name, item.notes) == ("New name", "hello")


def test_people_upsert_and_deactivate(tmp_path, setup, helpers):
    stale = helpers.person("S9", first_name="Left", last_name="School")
    existing = helpers.person("S1", first_name="Old", last_name="Name", class_group="9A")
    path = write_csv(
        tmp_path,
        [
            ["external_id", "first_name", "last_name", "grade", "class_group"],
            ["S1", "Old", "Name", "10", "10A"],
            ["S2", "New", "Student", "9", "9B"],
        ],
    )
    importer = PersonImporter(setup["admin"], {"default_kind": "student", "deactivate_missing": True})
    results = plan(importer, path)
    assert [r.action for r in results] == ["update", "create"]
    summary = importer.apply(results)
    existing.refresh_from_db()
    stale.refresh_from_db()
    assert existing.class_group == "10A" and Person.objects.filter(external_id="S2").exists()
    assert not stale.is_active and summary["deactivated"] == 1


def test_only_admins_can_deactivate_missing_people(client, tmp_path, setup, helpers):
    stale = helpers.person("S9")
    path = write_csv(tmp_path, [["external_id", "first_name", "last_name"], ["S1", "A", "B"]])
    importer = PersonImporter(setup["it_head"], {"default_kind": "student", "deactivate_missing": True})
    with pytest.raises(PermissionDenied):
        importer.apply(plan(importer, path))
    stale.refresh_from_db()
    assert stale.is_active

    client.force_login(setup["it_head"])
    upload = SimpleUploadedFile("people.csv", b"external_id,first_name,last_name\nS1,A,B\n")
    client.post(reverse("dataio:upload", args=["people"]), {"file": upload, "deactivate_missing": "on"})
    (info,) = [v for k, v in client.session.items() if k.startswith("import-")]
    assert info["options"]["deactivate_missing"] is False


def test_people_duplicate_ids_in_file(tmp_path, setup):
    path = write_csv(
        tmp_path,
        [
            ["external_id", "first_name", "last_name"],
            ["S1", "A", "B"],
            ["S1", "C", "D"],
        ],
    )
    results = plan(PersonImporter(setup["it_head"]), path)
    assert results[1].action == "error"


def test_bulk_checkout_import(tmp_path, setup, helpers, it):
    a = helpers.item(it, name="CB1")
    b = helpers.item(it, name="CB2")
    helpers.person("S1")
    helpers.person("S2")
    due = timezone.localdate() + timedelta(days=100)
    path = write_csv(
        tmp_path,
        [
            ["tag", "borrower_id", "due_on"],
            [a.tag, "S1", due.isoformat()],
            [b.tag, "S2", ""],
        ],
    )
    importer = CheckoutImporter(setup["it_staff"])
    importer.apply(plan(importer, path))
    assert Checkout.objects.open().count() == 2
    assert Checkout.objects.get(item=a).due_on == due


def test_bulk_checkout_rejects_same_asset_twice(tmp_path, setup, helpers, it):
    a = helpers.item(it)
    helpers.person("S1")
    helpers.person("S2")
    path = write_csv(tmp_path, [["tag", "borrower_id"], [a.tag, "S1"], [a.tag, "S2"]])
    results = plan(CheckoutImporter(setup["it_staff"]), path)
    assert results[1].action == "error"


def test_upload_preview_confirm_views(client, setup, it):
    client.force_login(setup["it_head"])
    upload = SimpleUploadedFile(
        "items.csv", b"department,category,name\nIT,Laptops,Via web\n", content_type="text/csv"
    )
    response = client.post(reverse("dataio:upload", args=["items"]), {"file": upload})
    assert response.status_code == 302
    preview_url = response["Location"]
    assert "Via web" in client.get(preview_url).content.decode()
    response = client.post(preview_url)
    assert response.status_code == 302
    assert Item.objects.filter(name="Via web").exists()


def test_import_requires_head(client, setup):
    client.force_login(setup["it_staff"])
    assert client.get(reverse("dataio:upload", args=["items"])).status_code == 403
    assert client.get(reverse("dataio:upload", args=["checkouts"])).status_code == 200


@pytest.mark.parametrize(
    "text,expected",
    [("2026-03-04", (2026, 3, 4)), ("04/03/2026", (2026, 3, 4)), ("4.3.26", (2026, 3, 4))],
)
def test_parse_date_dmy(text, expected):
    assert parse_date(text).timetuple()[:3] == expected


@pytest.mark.parametrize("key", ["items", "people"])
def test_sample_files_import_cleanly(settings, key):
    from django.core.management import call_command

    from accounts.models import Role
    from core.dataio.importers import IMPORTERS
    from tests.conftest import make_user

    call_command("seed_school", verbosity=0)
    admin = make_user("sample-admin", superuser=True)
    assert admin.has_role_anywhere(Role.HEAD)
    results = plan(IMPORTERS[key](admin), settings.BASE_DIR / "samples" / f"{key}.csv")
    assert not [r for r in results if r.errors], [(r.line, r.errors) for r in results if r.errors]


def test_upload_page_lists_columns(client, setup):
    client.force_login(setup["it_head"])
    body = client.get(reverse("dataio:upload", args=["people"])).content.decode()
    assert "external_id" in body and "Students &amp; staff" in body
