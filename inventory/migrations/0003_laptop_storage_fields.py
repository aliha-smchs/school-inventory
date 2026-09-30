"""Add hard drive size and type (SSD/HDD) to the existing Laptops category."""

from django.db import migrations

STORAGE_FIELDS = [
    {"key": "storage_gb", "label": "Hard drive size (GB)", "type": "number"},
    {
        "key": "storage_type",
        "label": "Hard drive type",
        "type": "choice",
        "choices": ["SSD", "HDD"],
        "widget": "radio",
    },
]


def add_storage_fields(apps, schema_editor):
    Category = apps.get_model("inventory", "Category")
    for category in Category.objects.filter(name="Laptops"):
        fields = list(category.custom_fields or [])
        keys = {f.get("key") for f in fields}
        added = [f for f in STORAGE_FIELDS if f["key"] not in keys]
        if added:
            category.custom_fields = fields + added
            category.save(update_fields=["custom_fields"])


def remove_storage_fields(apps, schema_editor):
    Category = apps.get_model("inventory", "Category")
    keys = {f["key"] for f in STORAGE_FIELDS}
    for category in Category.objects.filter(name="Laptops"):
        category.custom_fields = [f for f in category.custom_fields or [] if f.get("key") not in keys]
        category.save(update_fields=["custom_fields"])


class Migration(migrations.Migration):
    dependencies = [("inventory", "0002_initial")]

    operations = [migrations.RunPython(add_storage_fields, remove_storage_fields)]
