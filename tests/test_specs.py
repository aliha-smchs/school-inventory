"""Category custom fields (specs), e.g. a laptop's hard drive size and SSD/HDD type."""

from importlib import import_module

import pytest
from django import forms
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.urls import reverse

from core.management.commands.seed_school import LAPTOP_STORAGE_FIELDS
from inventory.forms import DatalistInput, spec_fields
from inventory.models import Category, Item, Kind, validate_custom_fields

pytestmark = pytest.mark.django_db

STORAGE_FIELDS = import_module("inventory.migrations.0003_laptop_storage_fields").STORAGE_FIELDS


def test_seeded_laptops_have_hard_drive_fields():
    call_command("seed_school", verbosity=0)
    keys = [f["key"] for f in Category.objects.get(name="Laptops").custom_fields]
    assert keys == ["cpu", "ram_gb", "storage_gb", "storage_type"]


def test_radio_choice_renders_as_radio_buttons(it, helpers):
    category = helpers.category(it, "Laptops", custom_fields=STORAGE_FIELDS)
    fields = spec_fields(category)
    assert isinstance(fields["spec__storage_type"].widget, forms.RadioSelect)
    assert list(fields["spec__storage_type"].choices) == [("SSD", "SSD"), ("HDD", "HDD")]
    assert isinstance(fields["spec__storage_gb"], forms.DecimalField)


def test_unknown_widget_is_rejected():
    with pytest.raises(ValidationError):
        validate_custom_fields([{"key": "x", "type": "choice", "choices": ["a"], "widget": "slider"}])


def test_combo_choice_is_a_text_box_with_suggestions(it, helpers):
    category = helpers.category(it, "Laptops", custom_fields=LAPTOP_STORAGE_FIELDS)
    field = spec_fields(category)["spec__storage_type"]
    assert isinstance(field.widget, DatalistInput)
    html = field.widget.render("spec__storage_type", "", {"id": "id_spec__storage_type"})
    assert 'type="text"' in html and 'list="id_spec__storage_type-options"' in html
    assert (
        '<datalist id="id_spec__storage_type-options"><option value="SSD"><option value="HDD"></datalist>'
        in html
    )
    assert field.clean("ssd") == "SSD"  # a suggestion in another case is stored as listed
    assert field.clean("NVMe") == "NVMe"  # anything else can be typed
    assert field.clean("") == ""


@pytest.mark.parametrize("typed,stored", [("SSD", "SSD"), ("hdd", "HDD"), ("NVMe SSD", "NVMe SSD")])
def test_add_laptop_with_hard_drive(client, it, users, helpers, typed, stored):
    category = helpers.category(it, "Laptops", custom_fields=LAPTOP_STORAGE_FIELDS)
    client.force_login(users["it_staff"])
    url = reverse("inventory:item_create", args=[Kind.ASSET])
    form_page = client.get(url, {"category": category.pk}).content.decode()
    partial = client.get(reverse("inventory:spec_fields"), {"category": category.pk}).content.decode()
    assert 'name="spec__storage_type"' in partial and '<option value="HDD">' in partial
    assert 'type="radio"' not in partial
    assert "Hard drive size (GB)" in partial and form_page
    response = client.post(
        url,
        {
            "department": it.pk,
            "category": category.pk,
            "name": "Dell Latitude 7450",
            "spec__storage_gb": "512",
            "spec__storage_type": typed,
        },
    )
    assert response.status_code == 302
    item = Item.objects.get(name="Dell Latitude 7450")
    assert item.specs == {"storage_gb": 512, "storage_type": stored}
    detail = client.get(item.get_absolute_url()).content.decode()
    assert "Hard drive type" in detail and stored in detail and "512" in detail


def test_migration_turns_radio_into_text_box(it, helpers):
    migration = import_module("inventory.migrations.0006_category_combo_widget_help")
    category = helpers.category(it, "Laptops", custom_fields=STORAGE_FIELDS)
    migration.radio_to_combo(apps, None)
    category.refresh_from_db()
    assert category.custom_fields[1]["widget"] == "combo"
    migration.combo_to_radio(apps, None)
    category.refresh_from_db()
    assert category.custom_fields[1]["widget"] == "radio"


def test_migration_adds_fields_to_existing_laptops_once(it, helpers):
    migration = import_module("inventory.migrations.0003_laptop_storage_fields")
    category = helpers.category(
        it, "Laptops", custom_fields=[{"key": "cpu", "label": "Processor", "type": "text"}]
    )
    migration.add_storage_fields(apps, None)
    migration.add_storage_fields(apps, None)  # running twice changes nothing
    category.refresh_from_db()
    assert [f["key"] for f in category.custom_fields] == ["cpu", "storage_gb", "storage_type"]
    migration.remove_storage_fields(apps, None)
    category.refresh_from_db()
    assert [f["key"] for f in category.custom_fields] == ["cpu"]
