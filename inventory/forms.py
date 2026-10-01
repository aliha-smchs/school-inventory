from datetime import date
from decimal import Decimal

from django import forms
from django.utils.html import format_html, format_html_join

from accounts.models import Department, Role

from .models import (
    MONEY,
    OPEN_MAINTENANCE,
    QTY,
    Attachment,
    Category,
    Condition,
    DisposalMethod,
    Item,
    Kind,
    Location,
    MaintenanceKind,
    MaintenanceRecord,
    MaintenanceStatus,
    StockLot,
)


class DateInput(forms.DateInput):
    input_type = "date"

    def __init__(self, attrs=None):
        super().__init__(attrs, format="%Y-%m-%d")


class DatalistInput(forms.TextInput):
    """A text box with a drop-down of suggestions; anything else can still be typed."""

    def __init__(self, choices=(), attrs=None):
        super().__init__(attrs)
        self.choices = list(choices)

    def render(self, name, value, attrs=None, renderer=None):
        list_id = f"{(attrs or {}).get('id') or name}-options"
        attrs = {"placeholder": "Select or type…", **(attrs or {}), "list": list_id, "autocomplete": "off"}
        return format_html(
            '{}<datalist id="{}">{}</datalist>',
            super().render(name, value, attrs, renderer),
            list_id,
            format_html_join("", '<option value="{}">', ((c,) for c in self.choices)),
        )


class SuggestedChoiceField(forms.CharField):
    """Free text with suggested choices; a suggestion typed in another case is stored as listed."""

    def __init__(self, *, choices, **kwargs):
        self.choices = list(choices)
        super().__init__(widget=DatalistInput(self.choices), max_length=200, **kwargs)

    def clean(self, value):
        value = super().clean(value)
        return next((c for c in self.choices if c.lower() == value.lower()), value)


SPEC_PREFIX = "spec__"


def spec_fields(category):
    """Form fields for a category's custom fields, keyed 'spec__<key>'."""
    fields = {}
    for spec in (category.custom_fields if category else []) or []:
        label = spec.get("label") or spec["key"].replace("_", " ").capitalize()
        required = bool(spec.get("required"))
        kind = spec.get("type", "text")
        if kind == "number":
            field = forms.DecimalField(label=label, required=required)
        elif kind == "date":
            field = forms.DateField(label=label, required=required, widget=DateInput())
        elif kind == "choice" and spec.get("widget") == "combo":
            field = SuggestedChoiceField(label=label, required=required, choices=spec.get("choices", []))
        elif kind == "choice" and spec.get("widget") == "radio":
            choices = [(c, c) for c in spec.get("choices", [])]
            field = forms.ChoiceField(
                label=label, required=required, choices=choices, widget=forms.RadioSelect
            )
        elif kind == "choice":
            choices = [("", "—")] + [(c, c) for c in spec.get("choices", [])]
            field = forms.ChoiceField(label=label, required=required, choices=choices)
        elif kind == "bool":
            field = forms.BooleanField(label=label, required=False)
        else:
            field = forms.CharField(label=label, required=required, max_length=200)
        field.help_text = spec.get("help", "")
        fields[f"{SPEC_PREFIX}{spec['key']}"] = field
    return fields


def spec_value(value):
    """Make a cleaned spec value JSON-friendly."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, date):
        return value.isoformat()
    return value


class ItemForm(forms.ModelForm):
    COMMON = [
        "department",
        "category",
        "name",
        "tag",
        "home_location",
        "manufacturer",
        "model_number",
        "supplier",
        "purchase_date",
        "purchase_cost",
        "notes",
    ]
    BY_KIND = {
        Kind.ASSET: ["serial_number", "mac_address", "condition"],
        Kind.STOCK: ["unit", "reorder_level"],
        Kind.LICENSE: ["seat_count", "license_key", "expires_on"],
    }

    class Meta:
        model = Item
        fields = [
            "department",
            "category",
            "name",
            "tag",
            "home_location",
            "manufacturer",
            "model_number",
            "supplier",
            "purchase_date",
            "purchase_cost",
            "notes",
            "serial_number",
            "mac_address",
            "condition",
            "unit",
            "reorder_level",
            "seat_count",
            "license_key",
            "expires_on",
        ]
        widgets = {
            "purchase_date": DateInput(),
            "expires_on": DateInput(),
            "notes": forms.Textarea(attrs={"rows": 3}),
        }
        labels = {"home_location": "Location"}

    def __init__(self, *args, user, kind=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.user = user
        self.kind = self.instance.kind if self.instance.pk else kind
        keep = set(self.COMMON) | set(self.BY_KIND[self.kind])
        for name in list(self.fields):
            if name not in keep:
                del self.fields[name]

        departments = Department.objects.for_user(user, Role.STAFF).active()
        self.fields["department"].queryset = departments
        if not self.instance.pk and departments.count() == 1:
            self.fields["department"].initial = departments.first()
        if self.instance.pk:
            # Moving items between departments is an admin job (tags carry the department code).
            self.fields["department"].disabled = True

        self.fields["category"].queryset = (
            Category.objects.for_user(user, Role.STAFF)
            .active()
            .filter(default_kind=self.kind)
            .select_related("department")
        )
        self.fields["home_location"].queryset = Location.objects.filter(is_active=True)
        self.fields["department"].empty_label = "Select department"
        self.fields["home_location"].empty_label = "No fixed location"
        if "condition" in self.fields:
            self.fields["condition"].choices = [("", "Select condition"), *Condition.choices]
        self.fields["tag"].required = False
        if self.instance.pk:
            self.fields["tag"].help_text = "Changing a tag means reprinting its label."
        if "unit" in self.fields:
            self.fields["unit"].required = False

        self.category = self._current_category()
        self.fields.update(spec_fields(self.category))
        for key, value in (self.instance.specs or {}).items():
            if f"{SPEC_PREFIX}{key}" in self.fields:
                self.initial.setdefault(f"{SPEC_PREFIX}{key}", value)

    def _current_category(self):
        raw = self.data.get(self.add_prefix("category")) if self.is_bound else self.initial.get("category")
        if raw:
            try:
                return self.fields["category"].queryset.get(pk=getattr(raw, "pk", raw))
            except (Category.DoesNotExist, ValueError, TypeError):
                return None
        return self.instance.category if self.instance.category_id else None

    @property
    def spec_bound_fields(self):
        return [self[name] for name in self.fields if name.startswith(SPEC_PREFIX)]

    @property
    def main_bound_fields(self):
        return [self[name] for name in self.fields if not name.startswith(SPEC_PREFIX)]

    def clean(self):
        cleaned = super().clean()
        department = cleaned.get("department")
        category = cleaned.get("category")
        if department and category and category.department_id not in (None, department.pk):
            self.add_error("category", "Choose a category of this department or a shared one.")
        return cleaned

    def save(self, commit=True):
        item = super().save(commit=False)
        item.kind = self.kind
        specs = dict(item.specs or {})
        for name, value in self.cleaned_data.items():
            if name.startswith(SPEC_PREFIX):
                key = name.removeprefix(SPEC_PREFIX)
                if value in (None, "", False):
                    specs.pop(key, None)
                else:
                    specs[key] = spec_value(value)
        item.specs = specs
        if not item.pk:
            item.created_by = self.user
            if item.kind == Kind.ASSET and not item.condition:
                item.condition = Condition.GOOD
        if commit:
            item.save()
        return item


class InitialStockForm(forms.Form):
    """Optional first delivery when creating a stock item."""

    quantity = forms.DecimalField(label="Quantity on hand", required=False, min_value=0, **QTY)
    lot_number = forms.CharField(label="Lot / batch", required=False, max_length=60)
    expiry_date = forms.DateField(required=False, widget=DateInput())
    location = forms.ModelChoiceField(
        queryset=Location.objects.filter(is_active=True),
        required=False,
        label="Stored in",
        empty_label="Not specified",
    )

    prefix = "stock"


class BulkSerialsForm(forms.Form):
    serials = forms.CharField(
        label="Add several at once",
        required=False,
        widget=forms.Textarea(attrs={"rows": 4, "placeholder": "One serial number per line"}),
        help_text=(
            "Creates one asset per serial number with the details above. "
            "Tags are generated; MAC IDs are left empty."
        ),
    )

    prefix = "bulk"

    def serial_list(self):
        raw = self.cleaned_data.get("serials", "")
        return [line.strip() for line in raw.splitlines() if line.strip()]


# ---------------------------------------------------------------------------
# Stock actions
# ---------------------------------------------------------------------------


class ReceiveStockForm(forms.Form):
    quantity = forms.DecimalField(min_value=Decimal("0.001"), **QTY)
    lot_number = forms.CharField(label="Lot / batch number", required=False, max_length=60)
    expiry_date = forms.DateField(required=False, widget=DateInput())
    location = forms.ModelChoiceField(
        queryset=Location.objects.filter(is_active=True),
        required=False,
        label="Stored in",
        empty_label="Not specified",
    )
    unit_cost = forms.DecimalField(required=False, min_value=0, **MONEY)
    supplier = forms.CharField(required=False, max_length=150)
    note = forms.CharField(required=False, max_length=255)

    def __init__(self, *args, item, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["quantity"].label = f"Quantity ({item.unit})"
        if item.category.track_expiry:
            self.fields["expiry_date"].required = True
        if item.home_location_id:
            self.fields["location"].initial = item.home_location_id


class UseStockForm(forms.Form):
    quantity = forms.DecimalField(min_value=Decimal("0.001"), **QTY)
    lot = forms.ModelChoiceField(
        queryset=StockLot.objects.none(),
        required=False,
        label="From lot",
        empty_label="Automatic (earliest expiry first)",
    )
    note = forms.CharField(required=False, max_length=255, help_text="e.g. class or purpose")

    def __init__(self, *args, item, **kwargs):
        super().__init__(*args, **kwargs)
        self.fields["quantity"].label = f"Quantity used ({item.unit})"
        self.fields["lot"].queryset = item.lots.filter(quantity__gt=0)


class AdjustLotForm(forms.Form):
    new_quantity = forms.DecimalField(label="Counted quantity", min_value=0, **QTY)
    note = forms.CharField(required=False, max_length=255)


class WriteOffForm(forms.Form):
    quantity = forms.DecimalField(
        required=False,
        min_value=Decimal("0.001"),
        help_text="Leave empty to write off the whole lot.",
        **QTY,
    )
    note = forms.CharField(label="Reason", max_length=255)


class DisposeForm(forms.Form):
    method = forms.ChoiceField(choices=DisposalMethod.choices)
    disposed_on = forms.DateField(initial=date.today, widget=DateInput())
    note = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)


# ---------------------------------------------------------------------------
# Maintenance & attachments
# ---------------------------------------------------------------------------


class MaintenanceForm(forms.ModelForm):
    class Meta:
        model = MaintenanceRecord
        fields = ["kind", "problem", "out_of_service", "vendor"]
        widgets = {"problem": forms.Textarea(attrs={"rows": 3})}

    def __init__(self, *args, item, **kwargs):
        super().__init__(*args, **kwargs)
        if item.kind != Kind.ASSET:
            del self.fields["out_of_service"]
        self.fields["kind"].choices = MaintenanceKind.choices


class MaintenanceUpdateForm(forms.Form):
    status = forms.ChoiceField(choices=[(s.value, s.label) for s in OPEN_MAINTENANCE])
    vendor = forms.CharField(required=False, max_length=150)
    cost = forms.DecimalField(required=False, min_value=0, **MONEY)
    note = forms.CharField(required=False, max_length=500, label="Progress note")


class MaintenanceCloseForm(forms.Form):
    outcome = forms.ChoiceField(
        choices=[
            (MaintenanceStatus.DONE.value, "Done — back in service"),
            (MaintenanceStatus.NOT_REPAIRABLE.value, "Not repairable"),
        ]
    )
    resolution = forms.CharField(widget=forms.Textarea(attrs={"rows": 3}), required=False)
    cost = forms.DecimalField(required=False, min_value=0, **MONEY)
    condition = forms.ChoiceField(choices=[("", "Unchanged")] + list(Condition.choices), required=False)
    completed_on = forms.DateField(initial=date.today, widget=DateInput())


MAX_ATTACHMENT_BYTES = 20 * 1024 * 1024


class AttachmentForm(forms.ModelForm):
    class Meta:
        model = Attachment
        fields = ["file", "kind", "title"]

    def clean_file(self):
        file = self.cleaned_data["file"]
        if file and file.size > MAX_ATTACHMENT_BYTES:
            raise forms.ValidationError(f"Files can be at most {MAX_ATTACHMENT_BYTES // 1024 // 1024} MB.")
        return file
