"""Category custom fields (specs), e.g. a laptop's hard drive size and SSD/HDD type."""

from importlib import import_module

import pytest
from django import forms
from django.apps import apps
from django.core.exceptions import ValidationError
from django.core.management import call_command
from django.urls import reverse

from inventory.forms import spec_fields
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


def test_add_laptop_with_hard_drive(client, it, users, helpers):
    category = helpers.category(it, "Laptops", custom_fields=STORAGE_FIELDS)
    client.force_login(users["it_staff"])
    url = reverse("inventory:item_create", args=[Kind.ASSET])
    form_page = client.get(url, {"category": category.pk}).content.decode()
    partial = client.get(reverse("inventory:spec_fields"), {"category": category.pk}).content.decode()
    assert 'type="radio" name="spec__storage_type" value="SSD"' in partial
    assert "Hard drive size (GB)" in partial and form_page
    response = client.post(
        url,
        {
            "department": it.pk,
            "category": category.pk,
            "name": "Dell Latitude 7450",
            "spec__storage_gb": "512",
            "spec__storage_type": "SSD",
        },
    )
    assert response.status_code == 302
    item = Item.objects.get(name="Dell Latitude 7450")
    assert item.specs == {"storage_gb": 512, "storage_type": "SSD"}
    detail = client.get(item.get_absolute_url()).content.decode()
    assert "Hard drive type" in detail and "SSD" in detail and "512" in detail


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
