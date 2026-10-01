from decimal import Decimal

from django import forms

from inventory.forms import DateInput
from inventory.models import QTY, Condition, Location

from .models import Person


class CheckoutForm(forms.Form):
    borrower_type = forms.ChoiceField(
        choices=[("person", "A person"), ("location", "A room / location")],
        widget=forms.RadioSelect,
        initial="person",
        label="Lend to",
    )
    person = forms.ModelChoiceField(
        queryset=Person.objects.active(), required=False, widget=forms.HiddenInput
    )
    location = forms.ModelChoiceField(
        queryset=Location.objects.filter(is_active=True),
        required=False,
        label="Room / location",
        empty_label="Select a room",
    )
    quantity = forms.DecimalField(min_value=Decimal("0.001"), initial=1, **QTY)
    due_on = forms.DateField(
        required=False, widget=DateInput(), label="Due back", help_text="Empty = no due date."
    )
    condition_out = forms.ChoiceField(
        choices=[("", "Not recorded")] + list(Condition.choices), required=False, label="Condition when lent"
    )
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, item, **kwargs):
        super().__init__(*args, **kwargs)
        self.item = item
        if item.is_stock:
            self.fields["quantity"].label = f"Quantity ({item.unit})"
            del self.fields["condition_out"]
        else:
            del self.fields["quantity"]
            if not item.is_asset:
                del self.fields["condition_out"]
            else:
                self.fields["condition_out"].initial = item.condition

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("borrower_type") == "person":
            cleaned["location"] = None
            if not cleaned.get("person"):
                self.add_error("person", "Search for and choose the borrower.")
        else:
            cleaned["person"] = None
            if not cleaned.get("location"):
                self.add_error("location", "Choose a room or location.")
        return cleaned

    def service_kwargs(self):
        data = self.cleaned_data
        return {
            "person": data["person"],
            "location": data["location"],
            "quantity": data.get("quantity") or 1,
            "due_on": data.get("due_on"),
            "note": data.get("note", ""),
            "condition_out": data.get("condition_out", ""),
        }


class ReturnForm(forms.Form):
    returned_quantity = forms.DecimalField(min_value=0, required=False, label="Quantity returned", **QTY)
    lost_quantity = forms.DecimalField(
        min_value=0, required=False, initial=0, label="Lost / not returned", **QTY
    )
    lost = forms.BooleanField(required=False, label="Not returned — mark as missing")
    condition_in = forms.ChoiceField(
        choices=[("", "Unchanged")] + list(Condition.choices), required=False, label="Condition on return"
    )
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, checkout, **kwargs):
        super().__init__(*args, **kwargs)
        item = checkout.item
        if item.is_stock:
            self.fields["returned_quantity"].initial = checkout.quantity
            self.fields["returned_quantity"].label = f"Quantity returned ({item.unit})"
            del self.fields["lost"]
            del self.fields["condition_in"]
        else:
            del self.fields["returned_quantity"]
            del self.fields["lost_quantity"]
            if not item.is_asset:
                del self.fields["lost"]
                del self.fields["condition_in"]

    def service_kwargs(self):
        data = self.cleaned_data
        if "lost" in data:
            lost = Decimal("1") if data["lost"] else Decimal("0")
            return {"lost_quantity": lost, "condition_in": data.get("condition_in", ""), "note": data["note"]}
        return {
            "returned_quantity": data.get("returned_quantity"),
            "lost_quantity": data.get("lost_quantity") or 0,
            "note": data["note"],
        }


class PersonForm(forms.ModelForm):
    class Meta:
        model = Person
        fields = [
            "kind",
            "first_name",
            "last_name",
            "external_id",
            "email",
            "grade",
            "class_group",
            "notes",
            "is_active",
        ]
        widgets = {"notes": forms.Textarea(attrs={"rows": 2})}

    def clean(self):
        cleaned = super().clean()
        if cleaned.get("kind") == "student" and not cleaned.get("external_id"):
            self.add_error("external_id", "Students need a student number.")
        return cleaned
