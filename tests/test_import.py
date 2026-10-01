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


def test_people_sample_file_imports_cleanly(settings, users):
    results = plan(PersonImporter(users["admin"]), settings.BASE_DIR / "samples" / "people.csv")
    assert not [r for r in results if r.errors], [(r.line, r.errors) for r in results if r.errors]


def test_upload_page_lists_columns(client, setup):
    client.force_login(setup["it_head"])
    body = client.get(reverse("dataio:upload", args=["people"])).content.decode()
    assert "external_id" in body and "Students &amp; staff" in body


LAPTOP_FIELDS = [
    {"key": "cpu", "label": "Processor", "type": "text"},
    {"key": "ram_gb", "label": "RAM (GB)", "type": "number"},
    {"key": "storage_type", "label": "Hard drive type", "type": "choice", "choices": ["SSD", "HDD"]},
    {"key": "warranty_until", "label": "Warranty until", "type": "date"},
    {"key": "touch", "label": "Touchscreen", "type": "bool"},
]


@pytest.fixture
def laptops(it, helpers):
    return helpers.category(it, "Laptops", Kind.ASSET, custom_fields=LAPTOP_FIELDS)


@pytest.mark.parametrize(
    "headers",
    [
        ["Processor", "RAM (GB)", "Hard drive type", "Warranty until", "Touchscreen"],
        ["cpu", "ram_gb", "storage_type", "warranty_until", "touch"],
        ["spec:cpu", "spec:ram_gb", "spec: storage_type", "spec:Warranty until", "SPEC:TOUCH"],
    ],
)
def test_custom_fields_by_label_or_key(tmp_path, users, laptops, headers):
    path = write_csv(
        tmp_path,
        [
            ["department", "category", "name", *headers],
            ["IT", "Laptops", "Dell 5440", "i5-1345U", "16 GB", "ssd", "20/08/2027", "Yes"],
        ],
    )
    importer = ItemImporter(users["it_head"])
    results = plan(importer, path)
    assert results[0].action == "create", results[0].errors
    assert importer.notices == []
    importer.apply(results)
    assert Item.objects.get(name="Dell 5440").specs == {
        "cpu": "i5-1345U",
        "ram_gb": 16,
        "storage_type": "SSD",
        "warranty_until": "2027-08-20",
        "touch": True,
    }


def test_custom_field_values_are_checked(tmp_path, users, laptops):
    path = write_csv(
        tmp_path,
        [
            [
                "department",
                "category",
                "name",
                "RAM (GB)",
                "Hard drive type",
                "Warranty until",
                "Touchscreen",
            ],
            ["IT", "Laptops", "Bad", "lots", "Floppy", "soon", "maybe"],
        ],
    )
    (result,) = plan(ItemImporter(users["it_head"]), path)
    assert result.action == "error"
    assert result.errors == [
        "RAM (GB): 'lots' is not a number.",
        "Hard drive type: 'Floppy' isn't one of: SSD, HDD.",
        "Warranty until: 'soon' is not a date (use YYYY-MM-DD).",
        "Touchscreen: 'maybe' should be yes or no.",
    ]


def test_combo_choice_accepts_other_values_and_required_fields(tmp_path, users, it, helpers):
    helpers.category(
        it,
        "Tablets",
        Kind.ASSET,
        custom_fields=[
            {"key": "os", "label": "OS", "type": "choice", "choices": ["iPadOS"], "widget": "combo"},
            {"key": "imei", "label": "IMEI", "type": "text", "required": True},
        ],
    )
    path = write_csv(
        tmp_path,
        [
            ["department", "category", "name", "OS", "IMEI"],
            ["IT", "Tablets", "A", "ipados", "35-1"],
            ["IT", "Tablets", "B", "Android", ""],
        ],
    )
    results = plan(ItemImporter(users["it_head"]), path)
    assert results[0].data["specs"] == {"os": "iPadOS", "imei": "35-1"}
    assert results[1].errors == ["IMEI is required for Tablets."]


def test_custom_field_columns_follow_each_rows_category(tmp_path, users, it, laptops, helpers):
    helpers.category(
        it, "Microscopes", Kind.ASSET, custom_fields=[{"key": "type", "label": "Type", "type": "text"}]
    )
    helpers.category(it, "Chromebooks", Kind.ASSET)
    path = write_csv(
        tmp_path,
        [
            ["department", "category", "name", "Type", "RAM (GB)", "Colour"],
            ["IT", "Microscopes", "Scope", "Stereo", "", "grey"],
            ["IT", "Laptops", "Dell", "", "8", ""],
            ["IT", "Chromebooks", "Acer", "", "4", ""],
        ],
    )
    importer = ItemImporter(users["it_head"])
    results = plan(importer, path)
    assert [r.data.get("specs") for r in results] == [{"type": "Stereo"}, {"ram_gb": 8}, None]
    assert importer.notices == [
        "Not imported — colour: not an item field or a custom field of the categories in this file.",
        "Not imported — ram_(gb) on row 4: the category of those rows has no such custom field.",
    ]


def test_update_custom_fields_lists_them_by_label(tmp_path, users, it, laptops, helpers):
    item = helpers.item(it, category=laptops, specs={"cpu": "i5", "ram_gb": 8, "storage_type": "Floppy"})
    path = write_csv(
        tmp_path,
        [
            ["tag", "name", "Processor", "RAM (GB)", "Hard drive type"],
            [item.tag, item.name, "i5", "16", "Floppy"],
        ],
    )
    importer = ItemImporter(users["it_head"])
    results = plan(importer, path)
    # A stored value that no longer fits the field stays as it is when the cell is unchanged.
    assert results[0].changes == ["RAM (GB)"]
    importer.apply(results)
    item.refresh_from_db()
    assert item.specs == {"cpu": "i5", "ram_gb": 16, "storage_type": "Floppy"}


def test_unknown_columns_are_reported_for_people(tmp_path, users):
    path = write_csv(
        tmp_path, [["external_id", "first_name", "last_name", "dob"], ["S1", "A", "B", "2010-01-01"]]
    )
    importer = PersonImporter(users["it_head"])
    plan(importer, path)
    assert importer.notices == ["Not imported — unknown column: dob."]


def test_preview_shows_ignored_columns(client, users, laptops):
    client.force_login(users["it_head"])
    upload = SimpleUploadedFile("items.csv", b"department,category,name,Colour\nIT,Laptops,X,red\n")
    response = client.post(reverse("dataio:upload", args=["items"]), {"file": upload})
    assert "Not imported — colour" in client.get(response["Location"]).content.decode()


def test_item_example_file_imports_custom_fields(client, tmp_path, users, it, laptops, helpers):
    helpers.category(
        it, "Servers", Kind.ASSET, custom_fields=[{"key": "mac_address", "label": "MAC address"}]
    )
    helpers.category(None, "Furniture", Kind.STOCK, default_unit="each")
    Location.objects.create(name="Library")
    client.force_login(users["it_head"])
    response = client.get(reverse("dataio:sample", args=["items"]))
    assert response["Content-Type"].startswith("application/vnd.openxmlformats")
    wb = load_workbook(io.BytesIO(response.content))
    assert wb.sheetnames == ["Items", "Guide", "Lists"] and wb["Lists"].sheet_state == "hidden"
    ws = wb["Items"]
    headers = [c.value for c in ws[1]]
    assert headers[:3] == ["Department", "Category", "Name"]
    assert {"Quantity", "Serial number", "Processor", "RAM (GB)", "Touchscreen", "spec:mac_address"} <= set(
        headers
    )
    assert "Seat count" not in headers  # no licence categories
    dropdowns = {
        headers[ws[str(v.sqref).split(":")[0]].column - 1] for v in ws.data_validations.dataValidation
    }
    assert dropdowns == {"Department", "Category", "Location", "Condition", "Hard drive type", "Touchscreen"}

    values = {
        "Department": "IT",
        "Category": "Laptops",
        "Name": "From example",
        "Location": "Library",
        "Processor": "i7",
        "RAM (GB)": 32,
        "Hard drive type": "HDD",
        "Touchscreen": "no",
    }
    for column, header in enumerate(headers, start=1):
        ws.cell(row=2, column=column, value=values.get(header))
    path = tmp_path / "filled.xlsx"
    wb.save(path)
    importer = ItemImporter(users["it_head"])
    results = plan(importer, path)
    assert results[0].action == "create", results[0].errors
    assert importer.notices == []
    importer.apply(results)
    assert Item.objects.get(name="From example").specs == {"cpu": "i7", "ram_gb": 32, "storage_type": "HDD"}


def test_item_example_for_one_category(client, users, laptops, sci, helpers):
    reagents = helpers.category(sci, "Reagents", Kind.STOCK, custom_fields=[{"key": "cas", "label": "CAS"}])
    client.force_login(users["it_head"])
    response = client.get(reverse("dataio:sample", args=["items"]), {"category": laptops.pk})
    assert 'filename="items-example-laptops.xlsx"' in response["Content-Disposition"]
    headers = [c.value for c in load_workbook(io.BytesIO(response.content))["Items"][1]]
    assert "Processor" in headers and "Quantity" not in headers
    assert client.get(reverse("dataio:sample", args=["items"]), {"category": reagents.pk}).status_code == 404
    assert client.get(reverse("dataio:sample", args=["items"]), {"category": "x"}).status_code == 404
    body = client.get(reverse("dataio:upload", args=["items"])).content.decode()
    assert "Download example" in body and f'value="{laptops.pk}"' in body and "Reagents" not in body
    client.force_login(users["it_staff"])
    assert client.get(reverse("dataio:sample", args=["items"])).status_code == 403
