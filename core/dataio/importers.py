"""
Spreadsheet imports: items, people (borrowers) and loans.

Each importer validates every row first (``plan``) so the user sees a preview with
row-numbered errors, then ``apply`` writes everything in one transaction. A file
with any error cannot be applied.
"""

import re
from dataclasses import dataclass, field
from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.conf import settings
from django.core.exceptions import PermissionDenied, ValidationError
from django.core.validators import validate_email
from django.db import models, transaction
from django.utils import timezone

from accounts.models import Department, Role
from circulation.models import Checkout, Person, PersonKind
from circulation.services import checkout_item, default_due_date
from inventory.forms import spec_value

from .exporters import READ_ONLY_COLUMNS
from inventory.models import (
    Category,
    Condition,
    Item,
    Kind,
    Location,
    Status,
    StockLot,
    normalize_mac,
    normalize_tag,
)
from inventory.services import InventoryError, receive_stock


class RowError(Exception):
    pass


@dataclass
class RowResult:
    line: int
    action: str = "create"  # create | update | unchanged | error
    label: str = ""
    errors: list[str] = field(default_factory=list)
    changes: list[str] = field(default_factory=list)
    data: dict = field(default_factory=dict)
    target: object = None


# ---------------------------------------------------------------------------
# Value parsing
# ---------------------------------------------------------------------------


def parse_date(value):
    value = (value or "").strip()
    if not value:
        return None
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(value[:10])
    except ValueError:
        pass
    match = re.fullmatch(r"(\d{1,2})[/.\-](\d{1,2})[/.\-](\d{2,4})", value)
    if match:
        a, b, year = (int(x) for x in match.groups())
        if year < 100:
            year += 2000
        day, month = (a, b) if settings.IMPORT_DATE_ORDER == "DMY" else (b, a)
        try:
            return date(year, month, day)
        except ValueError:
            pass
    raise RowError(f"'{value}' is not a date (use YYYY-MM-DD).")


def parse_decimal(value, *, allow_negative=False, field=None):
    """``field``: the model field the number is stored in, whose size limits it must fit."""
    value = (value or "").strip()
    if not value:
        return None
    cleaned = re.sub(r"[^\d.\-]", "", value.replace(",", ""))
    try:
        number = Decimal(cleaned)
    except InvalidOperation:
        raise RowError(f"'{value}' is not a number.") from None
    if number < 0 and not allow_negative:
        raise RowError(f"'{value}' can't be negative.")
    if field is not None:
        try:
            field.run_validators(int(number) if isinstance(field, models.IntegerField) else number)
        except ValidationError as error:
            raise RowError(f"'{value}': {error.messages[0]}") from None
    return number


def parse_int(value, *, field=None):
    number = parse_decimal(value, field=field)
    if number is None:
        return None
    if number != number.to_integral_value():
        raise RowError(f"'{value}' must be a whole number.")
    return int(number)


def parse_choice(value, choices, what):
    value = (value or "").strip()
    if not value:
        return ""
    for key, label in choices:
        if value.lower() in (str(key).lower(), str(label).lower()):
            return key
    raise RowError(f"Unknown {what} '{value}'. Use one of: {', '.join(str(k) for k, _ in choices)}.")


YES = {"1", "yes", "y", "true", "x"}
NO = {"0", "no", "n", "false"}


def parse_bool(value):
    return (value or "").strip().lower() in YES


def parse_spec(spec, value):
    """A cell for one of a category's custom fields, as stored in Item.specs. None means empty."""
    value = (value or "").strip()
    if not value:
        return None
    kind = spec.get("type", "text")
    if kind == "number":
        return spec_value(parse_decimal(value, allow_negative=True))
    if kind == "date":
        return parse_date(value).isoformat()
    if kind == "bool":
        if value.lower() not in YES | NO:
            raise RowError(f"'{value}' should be yes or no.")
        return value.lower() in YES or None
    if kind == "choice":
        choices = spec.get("choices", [])
        match = next((c for c in choices if c.lower() == value.lower()), None)
        if match is None and spec.get("widget") != "combo":
            raise RowError(f"'{value}' isn't one of: {', '.join(choices)}.")
        return match or value
    if len(value) > 200:
        raise RowError("is longer than 200 characters.")
    return value


SPEC_COLUMN_PREFIX = "spec:"


def spec_label(spec):
    return spec.get("label") or spec["key"]


def column_slug(text):
    """Compare column names loosely: 'RAM (GB)', 'ram_(gb)' and 'ram-gb' are all 'ram_gb'."""
    return re.sub(r"[^a-z0-9]+", "_", str(text).lower()).strip("_")


# ---------------------------------------------------------------------------
# Base
# ---------------------------------------------------------------------------


class Importer:
    do_not_call_in_templates = True  # templates read class attributes (title, help_columns)
    key = ""
    title = ""
    required_columns: tuple = ()
    known_columns: tuple = ()  # other columns are ignored, and the preview says so
    help_columns: list = []

    def __init__(self, user, options=None):
        self.user = user
        self.options = options or {}
        self.notices = []

    @classmethod
    def allowed(cls, user):
        return user.has_role_anywhere(Role.HEAD)

    def check_headers(self, headers):
        missing = [c for c in self.required_columns if c not in headers]
        if missing:
            raise RowError(f"Missing column(s): {', '.join(missing)}.")

    def plan(self, headers, rows):
        self.check_headers(headers)
        self.headers = headers
        results = []
        for row in rows:
            result = RowResult(line=row["_line"])
            try:
                self.plan_row(row, result)
            except RowError as error:
                result.errors.append(str(error))
            if result.errors:
                result.action = "error"
            results.append(result)
        self.check_duplicates(results)
        self.notices = self.column_notices()
        return results

    def column_notices(self):
        ignored = [h for h in self.headers if h and h not in self.known_columns]
        if not ignored:
            return []
        return [f"Not imported — unknown column{'s' if len(ignored) > 1 else ''}: {', '.join(ignored)}."]

    def check_duplicates(self, results):
        pass

    def plan_row(self, row, result):
        raise NotImplementedError

    def apply(self, results):
        if any(r.action == "error" for r in results):
            raise RowError("Fix the errors first.")
        summary = {"create": 0, "update": 0, "unchanged": 0}
        with transaction.atomic():
            for result in results:
                if result.action in ("create", "update"):
                    try:
                        self.apply_row(result)
                    except (InventoryError, ValidationError) as error:
                        message = error.messages[0] if isinstance(error, ValidationError) else str(error)
                        raise RowError(f"Row {result.line}: {message}") from None
                summary[result.action] = summary.get(result.action, 0) + 1
        return summary

    def apply_row(self, result):
        raise NotImplementedError


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------


class ItemImporter(Importer):
    key = "items"
    title = "Items"
    required_columns = ("name",)
    help_columns = [
        (
            "tag",
            "Optional. Existing tag to update that item, or a tag to keep for a new item. Empty = generate.",
        ),
        ("department", "Department code or name (required for new items)."),
        ("category", "Category name (required for new items)."),
        ("kind", "asset, stock or license. Defaults to the category's kind."),
        ("name", "Required."),
        ("condition", "new, good, fair, poor, broken (assets)."),
        ("location", "Room / location name (must already exist)."),
        ("serial_number, manufacturer, model, supplier, notes", "Text."),
        ("mac_address", "MAC ID of the device, e.g. 3C:22:FB:1A:2B:4C."),
        ("purchase_date, expires_on", "Dates, YYYY-MM-DD."),
        ("purchase_cost, reorder_level, seat_count", "Numbers."),
        ("unit", "Stock unit, e.g. each, box, mL."),
        ("quantity, lot_number, expiry_date", "New stock items only: opening stock."),
        (
            "custom fields",
            "One column per custom field, named as on the item form (e.g. RAM (GB)) or spec:<key>. "
            "Fill it only for rows whose category has that field.",
        ),
    ]
    known_columns = (
        "tag",
        "department",
        "category",
        "kind",
        "name",
        "condition",
        "location",
        "serial_number",
        "mac_address",
        "manufacturer",
        "model",
        "supplier",
        "notes",
        "unit",
        "purchase_date",
        "expires_on",
        "purchase_cost",
        "reorder_level",
        "seat_count",
        "quantity",
        "lot_number",
        "expiry_date",
        *READ_ONLY_COLUMNS,
    )

    TEXT = {
        "name": "name",
        "serial_number": "serial_number",
        "manufacturer": "manufacturer",
        "model": "model_number",
        "supplier": "supplier",
        "notes": "notes",
        "unit": "unit",
    }
    DATES = {
        "purchase_date": "purchase_date",
        "expires_on": "expires_on",
    }
    DECIMALS = {"purchase_cost": "purchase_cost", "reorder_level": "reorder_level"}

    def __init__(self, user, options=None):
        super().__init__(user, options)
        departments = Department.objects.for_user(user, Role.HEAD).active()
        self.departments = {}
        for dept in departments:
            self.departments[dept.code.lower()] = dept
            self.departments[dept.name.lower()] = dept
        self.all_departments = {d.code.lower(): d for d in Department.objects.all()} | {
            d.name.lower(): d for d in Department.objects.all()
        }
        self.locations = {loc.name.lower(): loc for loc in Location.objects.filter(is_active=True)}
        self.categories = list(Category.objects.active().select_related("department"))
        self.known_slugs = {column_slug(c) for c in self.known_columns}
        self._spec_columns = {}  # category pk -> {field key: candidate columns}
        self.matched_columns = set()  # columns used as a custom field on some row
        self.skipped_cells = {}  # column -> rows whose category has no such field

    def spec_columns(self, category):
        """
        {field key: columns} for the category's custom fields, best match first: spec:<key>,
        then the bare key, then the field's label. 'spec:' columns may also use the label.
        """
        if category.pk not in self._spec_columns:
            found = {}
            for spec in category.custom_fields or []:
                key_slug = column_slug(spec["key"])
                names = {key_slug, column_slug(spec_label(spec))}
                ranked = []
                for column in filter(None, self.headers):
                    explicit = column.startswith(SPEC_COLUMN_PREFIX)
                    slug = column_slug(column.removeprefix(SPEC_COLUMN_PREFIX))
                    if slug in names and (explicit or slug not in self.known_slugs):
                        ranked.append(((not explicit, slug != key_slug), column))
                if ranked:
                    found[spec["key"]] = [column for _, column in sorted(ranked)]
            self._spec_columns[category.pk] = found
        return self._spec_columns[category.pk]

    def find_category(self, name, department):
        name = name.strip().lower()
        matches = [c for c in self.categories if c.name.lower() == name and c.department_id == department.pk]
        matches = matches or [
            c for c in self.categories if c.name.lower() == name and c.department_id is None
        ]
        if not matches:
            raise RowError(f"Unknown category '{name}' for {department.code}.")
        return matches[0]

    def plan_row(self, row, result):
        tag = normalize_tag(row.get("tag", ""))
        item = (
            Item.objects.select_related("department", "category").filter(tag__iexact=tag).first()
            if tag
            else None
        )
        result.label = tag or row.get("name", "")

        dept_value = row.get("department", "").strip().lower()
        if item is not None:
            result.action = "update"
            result.target = item
            if not self.user.has_role(item.department_id, Role.HEAD):
                raise RowError(f"{tag} belongs to a department you don't manage.")
            if dept_value and self.all_departments.get(dept_value) != item.department:
                raise RowError(
                    f"{tag} is in {item.department.code}; moving items between departments isn't supported."
                )
            department = item.department
            kind = item.kind
        else:
            result.action = "create"
            if not dept_value:
                raise RowError("Department is required for new items.")
            department = self.departments.get(dept_value)
            if department is None:
                if dept_value in self.all_departments:
                    raise RowError(f"You can't add items to {row['department']}.")
                raise RowError(f"Unknown department '{row['department']}'.")
            if not row.get("category", "").strip():
                raise RowError("Category is required for new items.")
            if not row.get("name", "").strip():
                raise RowError("Name is required.")

        data = {}
        errors = []

        def attempt(fn):
            try:
                fn()
            except RowError as error:
                errors.append(str(error))

        if "category" in row and row["category"].strip():

            def set_category():
                category = self.find_category(row["category"], department)
                data["category"] = category

            attempt(set_category)
        category = data.get("category") or (item.category if item else None)

        if item is None:

            def set_kind():
                raw = row.get("kind", "").strip().lower().replace("licence", "license")
                data["kind"] = (
                    parse_choice(raw, Kind.choices, "kind")
                    if raw
                    else (category.default_kind if category else Kind.ASSET)
                )

            attempt(set_kind)
            kind = data.get("kind", Kind.ASSET)
            data["department"] = department
            if tag:
                data["tag"] = tag
        elif (
            row.get("kind", "").strip()
            and row["kind"].strip().lower().replace("licence", "license") != item.kind
        ):
            errors.append("The kind of an existing item can't be changed.")

        for column, attr in self.TEXT.items():
            if column in row:
                data[attr] = row[column].strip()
        if "name" in data and not data["name"]:
            errors.append("Name can't be empty.")
        if "mac_address" in row:
            raw = row["mac_address"].strip()
            mac = normalize_mac(raw) if raw else ""
            if mac is None:
                errors.append(f"'{raw}' is not a MAC ID (12 hex digits, e.g. 3C:22:FB:1A:2B:4C).")
            else:
                data["mac_address"] = mac
        for column, attr in self.DATES.items():
            if column in row:
                attempt(lambda c=column, a=attr: data.__setitem__(a, parse_date(row[c])))
        for column, attr in self.DECIMALS.items():
            if column in row:
                attempt(
                    lambda c=column, a=attr: data.__setitem__(
                        a, parse_decimal(row[c], field=Item._meta.get_field(a))
                    )
                )
        if "seat_count" in row:
            attempt(
                lambda: data.__setitem__(
                    "seat_count", parse_int(row["seat_count"], field=Item._meta.get_field("seat_count"))
                )
            )
        if "condition" in row:
            attempt(
                lambda: data.__setitem__(
                    "condition", parse_choice(row["condition"], Condition.choices, "condition")
                )
            )
        if "location" in row:
            name = row["location"].strip()
            if not name:
                data["home_location"] = None
            elif name.lower() in self.locations:
                data["home_location"] = self.locations[name.lower()]
            else:
                errors.append(f"Unknown location '{name}' — ask an admin to add it first.")

        specs = dict(item.specs) if item else {}
        used = set()
        for spec in (category.custom_fields if category else None) or []:
            key, label = spec["key"], spec_label(spec)
            required = spec.get("required") and spec.get("type") != "bool"
            columns = self.spec_columns(category).get(key)
            if not columns:
                if required and item is None:
                    errors.append(f"{label} is required for {category.name}.")
                continue
            used.update(columns)
            raw = next((v for v in (row.get(c, "").strip() for c in columns) if v), "")
            if item is not None and raw == _spec_text(specs.get(key)):
                continue  # unchanged: keep the stored value as it is
            try:
                value = parse_spec(spec, raw)
            except RowError as error:
                errors.append(f"{label}: {error}")
                continue
            if value is not None:
                specs[key] = value
            elif required:
                errors.append(f"{label} is required for {category.name}.")
            else:
                specs.pop(key, None)
        for column in self.headers:
            if not column.startswith(SPEC_COLUMN_PREFIX) or column in used:
                continue
            # A spec:<key> that isn't one of this category's fields (e.g. a field since removed).
            key = column.removeprefix(SPEC_COLUMN_PREFIX).strip()
            raw = row.get(column, "").strip()
            if not raw:
                specs.pop(key, None)
            elif raw != _spec_text(specs.get(key)):
                specs[key] = raw
        if specs != (item.specs if item else {}):
            data["specs"] = specs
        if category is not None:
            self.matched_columns |= used
            for column in self.headers:
                extra = column not in self.known_columns and not column.startswith(SPEC_COLUMN_PREFIX)
                if column and extra and column not in used and row.get(column, "").strip():
                    self.skipped_cells.setdefault(column, []).append(row["_line"])

        if item is None and kind == Kind.STOCK and row.get("quantity", "").strip():
            attempt(
                lambda: data.__setitem__(
                    "_quantity", parse_decimal(row["quantity"], field=StockLot._meta.get_field("quantity"))
                )
            )
            data["_lot_number"] = row.get("lot_number", "").strip()
            attempt(lambda: data.__setitem__("_expiry_date", parse_date(row.get("expiry_date", ""))))
            if category and category.track_expiry and not data.get("_expiry_date"):
                errors.append("This category tracks expiry: give an expiry_date for the opening stock.")

        if errors:
            result.errors.extend(errors)
            return

        if item is not None:
            labels = {s["key"]: spec_label(s) for s in (category.custom_fields if category else None) or []}
            for attr, value in data.items():
                current = getattr(item, attr)
                if attr == "specs":
                    changed = [k for k in {**current, **value} if current.get(k) != value.get(k)]
                    result.changes.extend(labels.get(k, k) for k in changed)
                elif _norm(current) != _norm(value):
                    result.changes.append(attr.replace("_", " "))
            if not result.changes:
                result.action = "unchanged"
        result.data = data

    def check_duplicates(self, results):
        seen = {}
        for result in results:
            tag = result.data.get("tag") or (result.target.tag if result.target else None)
            if not tag:
                continue
            if tag in seen:
                result.errors.append(f"Tag {tag} also appears on row {seen[tag]}.")
                result.action = "error"
            seen[tag] = result.line
            if result.action == "create" and Item.objects.filter(tag__iexact=tag).exists():
                result.errors.append(f"Tag {tag} is already used.")
                result.action = "error"

    def column_notices(self):
        unknown = [
            h
            for h in self.headers
            if h
            and h not in self.known_columns
            and not h.startswith(SPEC_COLUMN_PREFIX)
            and h not in self.matched_columns
        ]
        notices = []
        if unknown:
            notices.append(
                f"Not imported — {', '.join(unknown)}: not an item field or a custom field "
                "of the categories in this file."
            )
        for column, lines in self.skipped_cells.items():
            if column in self.matched_columns:
                notices.append(
                    f"Not imported — {column} on row{'s' if len(lines) > 1 else ''} {_row_list(lines)}: "
                    "the category of those rows has no such custom field."
                )
        return notices

    def apply_row(self, result):
        data = {k: v for k, v in result.data.items() if not k.startswith("_")}
        if result.action == "update":
            item = Item.objects.get(pk=result.target.pk)
            for attr, value in data.items():
                setattr(item, attr, value)
            item._change_reason = "Updated by import"
            item.full_clean(exclude=["tag"])
            item.save()
            return
        item = Item(created_by=self.user, **data)
        if item.kind == Kind.ASSET and not item.condition:
            item.condition = Condition.GOOD
        item._change_reason = "Created by import"
        item.full_clean(exclude=["tag"])
        item.save()
        quantity = result.data.get("_quantity")
        if quantity:
            receive_stock(
                item=item,
                by=self.user,
                quantity=quantity,
                lot_number=result.data.get("_lot_number", ""),
                expiry_date=result.data.get("_expiry_date"),
                location=item.home_location,
                note="Opening stock (import)",
            )


def _spec_text(value):
    """A stored spec value as it reads in an exported spreadsheet cell."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "yes" if value else "no"
    return str(value)


def _row_list(lines, limit=10):
    shown = ", ".join(str(n) for n in lines[:limit])
    return shown + (f" and {len(lines) - limit} more" if len(lines) > limit else "")


def _norm(value):
    if value is None:
        return ""
    if isinstance(value, Decimal):
        return value.normalize()
    if hasattr(value, "pk"):
        return value.pk
    return value


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------


class PersonImporter(Importer):
    key = "people"
    title = "Students & staff"
    required_columns = ("first_name", "last_name")
    help_columns = [
        ("external_id", "Student / staff number. Rows with an existing number update that person."),
        ("kind", "student or staff. Defaults to the choice below."),
        ("first_name, last_name", "Required."),
        ("email", "Optional."),
        ("grade", "Grade / year, e.g. 9."),
        ("class_group", "Class or homeroom, e.g. 9B."),
        ("active", "Optional yes/no."),
    ]
    FIELDS = ("first_name", "last_name", "email", "grade", "class_group")
    known_columns = ("external_id", "kind", *FIELDS, "active")

    def plan_row(self, row, result):
        kind_raw = row.get("kind", "").strip()
        kind = (
            parse_choice(kind_raw, PersonKind.choices, "kind")
            if kind_raw
            else self.options.get("default_kind", PersonKind.STUDENT)
        )
        external_id = row.get("external_id", "").strip()
        result.label = f"{row.get('first_name', '')} {row.get('last_name', '')} {external_id}".strip()
        data = {"kind": kind, "external_id": external_id}
        for name in self.FIELDS:
            if name in row:
                data[name] = row[name].strip()
        if not data.get("first_name") or not data.get("last_name"):
            raise RowError("First and last name are required.")
        if data.get("email"):
            try:
                validate_email(data["email"])
            except ValidationError:
                raise RowError(f"'{data['email']}' is not a valid email address.") from None
        if "active" in row and row["active"].strip():
            data["is_active"] = parse_bool(row["active"])
        elif self.options.get("reactivate", True):
            data["is_active"] = True
        if kind == PersonKind.STUDENT and not external_id:
            raise RowError("Students need an external_id (student number).")

        person = None
        if external_id:
            person = Person.objects.filter(kind=kind, external_id=external_id).first()
        elif data.get("email"):
            person = Person.objects.filter(kind=kind, email__iexact=data["email"]).first()
        if person:
            result.target = person
            result.changes = [k.replace("_", " ") for k, v in data.items() if getattr(person, k) != v]
            result.action = "update" if result.changes else "unchanged"
        result.data = data

    def check_duplicates(self, results):
        seen = {}
        for result in results:
            key = (result.data.get("kind"), result.data.get("external_id"))
            if not key[1]:
                continue
            if key in seen:
                result.errors.append(f"ID {key[1]} also appears on row {seen[key]}.")
                result.action = "error"
            seen[key] = result.line

    def apply(self, results):
        if self.options.get("deactivate_missing") and not self.user.is_superuser:
            raise PermissionDenied
        summary = super().apply(results)
        if self.options.get("deactivate_missing"):
            kinds = {r.data["kind"] for r in results if r.data}
            ids = {r.data["external_id"] for r in results if r.data and r.data.get("external_id")}
            with transaction.atomic():
                stale = (
                    Person.objects.filter(kind__in=kinds, is_active=True)
                    .exclude(external_id="")
                    .exclude(external_id__in=ids)
                )
                count = 0
                for person in stale:
                    person.is_active = False
                    person._change_reason = "Not in latest import"
                    person.save()
                    count += 1
            summary["deactivated"] = count
        return summary

    def apply_row(self, result):
        if result.action == "update":
            person = Person.objects.get(pk=result.target.pk)
            for attr, value in result.data.items():
                setattr(person, attr, value)
            person._change_reason = "Updated by import"
            person.save()
        else:
            person = Person(**result.data)
            person._change_reason = "Created by import"
            person.save()


# ---------------------------------------------------------------------------
# Loans
# ---------------------------------------------------------------------------


class CheckoutImporter(Importer):
    key = "checkouts"
    title = "Loans (bulk check-out)"
    required_columns = ("tag",)
    help_columns = [
        ("tag", "Required. The item's asset tag."),
        ("borrower_id", "Student / staff number of the borrower…"),
        ("borrower_kind", "student (default) or staff."),
        ("room", "…or a location name instead of a person."),
        ("quantity", "For stock items. Default 1."),
        ("lent_on", "Optional date it was lent, for loans that started earlier. Defaults to today."),
        ("due_on", "Optional date. Defaults to the lend date plus the category's loan length."),
        ("note", "Optional."),
    ]
    known_columns = ("tag", "borrower_id", "borrower_kind", "room", "quantity", "lent_on", "due_on", "note")

    @classmethod
    def allowed(cls, user):
        return user.has_role_anywhere(Role.STAFF)

    def plan_row(self, row, result):
        tag = normalize_tag(row.get("tag", ""))
        result.label = tag
        item = Item.objects.for_user(self.user).select_related("category").filter(tag__iexact=tag).first()
        if item is None:
            raise RowError(f"No item with tag '{tag}' in your departments.")
        if not self.user.has_role(item.department_id, Role.STAFF):
            raise RowError(f"You can't lend items of {item.department}.")
        if item.kind == Kind.ASSET and item.status != Status.AVAILABLE:
            raise RowError(f"{tag} is {item.get_status_display().lower()}.")
        person = location = None
        borrower_id = row.get("borrower_id", "").strip()
        room = row.get("room", "").strip()
        if bool(borrower_id) == bool(room):
            raise RowError("Give either borrower_id or room.")
        if borrower_id:
            kind_raw = row.get("borrower_kind", "").strip()
            kind = (
                parse_choice(kind_raw, PersonKind.choices, "borrower kind")
                if kind_raw
                else PersonKind.STUDENT
            )
            person = Person.objects.filter(kind=kind, external_id=borrower_id).first()
            if person is None:
                raise RowError(f"No {kind} with ID {borrower_id}.")
        else:
            location = Location.objects.filter(name__iexact=room).first()
            if location is None:
                raise RowError(f"Unknown location '{room}'.")
        today = timezone.localdate()
        lent_on = parse_date(row.get("lent_on", ""))
        if lent_on and lent_on > today:
            raise RowError(f"The lend date {lent_on:%d %b %Y} is in the future.")
        due_on = parse_date(row.get("due_on", "")) or default_due_date(item, today=lent_on or today)
        if lent_on and due_on and due_on < lent_on:
            raise RowError(f"Due date {due_on:%d %b %Y} is before the lend date {lent_on:%d %b %Y}.")
        quantity = parse_decimal(
            row.get("quantity", ""), field=Checkout._meta.get_field("quantity")
        ) or Decimal("1")
        result.target = item
        result.data = {
            "item": item,
            "person": person,
            "location": location,
            "due_on": due_on,
            "quantity": quantity,
            "note": row.get("note", "").strip(),
            # A past date starts the loan at the beginning of that day; today means now.
            "lent_at": (
                timezone.make_aware(datetime.combine(lent_on, time.min))
                if lent_on and lent_on < today
                else None
            ),
        }
        result.changes = [
            f"→ {person or location}"
            + (f", lent {lent_on:%d %b %Y}" if lent_on and lent_on < today else "")
            + (f", due {due_on:%d %b %Y}" if due_on else "")
        ]

    def check_duplicates(self, results):
        seen = {}
        for result in results:
            item = result.data.get("item")
            if item is None or item.kind != Kind.ASSET:
                continue
            if item.pk in seen:
                result.errors.append(f"{item.tag} also appears on row {seen[item.pk]}.")
                result.action = "error"
            seen[item.pk] = result.line

    def apply_row(self, result):
        checkout_item(by=self.user, **result.data)


IMPORTERS = {cls.key: cls for cls in (ItemImporter, PersonImporter, CheckoutImporter)}
