import re
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.db.models import DecimalField, F, OuterRef, Q, Subquery, Sum, Value
from django.db.models.functions import Coalesce
from django.urls import reverse
from django.utils import timezone
from django.utils.text import get_valid_filename
from simple_history.models import HistoricalRecords

from accounts.models import Department, Role
from accounts.scoping import ScopedQuerySet

QTY = {"max_digits": 12, "decimal_places": 3}
MONEY = {"max_digits": 10, "decimal_places": 2}


class Kind(models.TextChoices):
    ASSET = "asset", "Asset"
    STOCK = "stock", "Stock / consumable"
    LICENSE = "license", "Software licence"


class Status(models.TextChoices):
    AVAILABLE = "available", "Available"
    CHECKED_OUT = "checked_out", "Checked out"
    IN_REPAIR = "in_repair", "In repair"
    MISSING = "missing", "Missing"
    DISPOSED = "disposed", "Disposed"


class Condition(models.TextChoices):
    NEW = "new", "New"
    GOOD = "good", "Good"
    FAIR = "fair", "Fair"
    POOR = "poor", "Poor"
    BROKEN = "broken", "Broken"


class DisposalMethod(models.TextChoices):
    EWASTE = "e-waste", "E-waste / recycled"
    SOLD = "sold", "Sold"
    DONATED = "donated", "Donated"
    SCRAPPED = "scrapped", "Scrapped"
    LOST = "lost", "Lost"
    STOLEN = "stolen", "Stolen"
    EXPIRED = "expired", "Expired / used up"
    OTHER = "other", "Other"


# ---------------------------------------------------------------------------
# Locations & categories
# ---------------------------------------------------------------------------


class Location(models.Model):
    """A room, lab, store or building. Shared by the whole school."""

    name = models.CharField(max_length=100, unique=True)
    building = models.CharField(max_length=100, blank=True)
    room_code = models.CharField(max_length=30, blank=True)
    is_active = models.BooleanField(default=True)
    history = HistoricalRecords()

    class Meta:
        ordering = ["building", "name"]

    def __str__(self):
        return self.name


CUSTOM_FIELD_TYPES = ("text", "number", "date", "choice", "bool")


def validate_custom_fields(value):
    """Category.custom_fields is a list of {key, label, type, choices?, required?}."""
    if not isinstance(value, list):
        raise ValidationError("Custom fields must be a list.")
    keys = set()
    for i, spec in enumerate(value, start=1):
        if not isinstance(spec, dict):
            raise ValidationError(f"Field {i} must be an object.")
        key = spec.get("key", "")
        if not key or not str(key).isidentifier():
            raise ValidationError(f"Field {i}: 'key' must be a simple name like cas_number.")
        if key in keys:
            raise ValidationError(f"Field {i}: duplicate key '{key}'.")
        keys.add(key)
        if spec.get("type", "text") not in CUSTOM_FIELD_TYPES:
            raise ValidationError(f"Field {i}: type must be one of {', '.join(CUSTOM_FIELD_TYPES)}.")
        if spec.get("type") == "choice" and not spec.get("choices"):
            raise ValidationError(f"Field {i}: choice fields need a 'choices' list.")
        if spec.get("widget", "select") not in ("select", "radio", "combo"):
            raise ValidationError(f"Field {i}: widget must be select, radio or combo.")


class CategoryQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def for_user(self, user, min_role=Role.VIEWER):
        """Shared categories plus those of the user's departments."""
        if not getattr(user, "is_authenticated", False) or not user.is_active:
            return self.none()
        if user.is_superuser:
            return self
        return self.filter(Q(department__isnull=True) | Q(department__in=user.dept_ids(min_role)))


class Category(models.Model):
    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="categories",
        help_text="Leave empty for a category every department can use (e.g. Furniture).",
    )
    name = models.CharField(max_length=100)
    default_kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.ASSET)
    loanable = models.BooleanField(default=True, help_text="Items in this category can be checked out.")
    default_loan_days = models.PositiveIntegerField(
        null=True, blank=True, help_text="Default loan length. Empty means loans have no due date."
    )
    default_unit = models.CharField(max_length=20, blank=True, help_text="For stock, e.g. each, box, mL, g.")
    track_expiry = models.BooleanField(
        default=False, help_text="Stock lots have expiry dates (e.g. reagents)."
    )
    custom_fields = models.JSONField(
        default=list,
        blank=True,
        validators=[validate_custom_fields],
        help_text="Extra fields for items, e.g. "
        '[{"key": "cas_number", "label": "CAS number", "type": "text"}]. '
        'Types: text, number, date, choice (with a "choices" list; add "widget": "radio" for buttons '
        'or "widget": "combo" for a text box that suggests the choices), bool.',
    )
    is_active = models.BooleanField(default=True)
    history = HistoricalRecords()

    objects = CategoryQuerySet.as_manager()

    class Meta:
        ordering = ["department__name", "name"]
        verbose_name_plural = "categories"
        constraints = [
            models.UniqueConstraint(fields=["department", "name"], name="unique_category_per_department"),
            models.UniqueConstraint(
                fields=["name"], condition=Q(department__isnull=True), name="unique_shared_category"
            ),
        ]

    def __str__(self):
        return f"{self.name} ({self.department.code if self.department_id else 'shared'})"


# ---------------------------------------------------------------------------
# Items
# ---------------------------------------------------------------------------


def on_hand_subquery():
    lots = (
        StockLot.objects.filter(item=OuterRef("pk"))
        .order_by()
        .values("item")
        .annotate(total=Sum("quantity"))
        .values("total")
    )
    out = DecimalField(**QTY)
    return Coalesce(Subquery(lots, output_field=out), Value(Decimal("0")), output_field=out)


class ItemQuerySet(ScopedQuerySet):
    dept_path = "department"

    def active(self):
        return self.exclude(status=Status.DISPOSED)

    def with_on_hand(self):
        return self.annotate(on_hand=on_hand_subquery())

    def low_stock(self):
        return (
            self.active()
            .filter(kind=Kind.STOCK, reorder_level__isnull=False)
            .with_on_hand()
            .filter(on_hand__lte=F("reorder_level"))
        )

    def search(self, query):
        qs = self
        for term in query.lower().split():
            qs = qs.filter(search_text__contains=term)
        return qs

    def not_seen_since(self, cutoff):
        return (
            self.active()
            .filter(kind=Kind.ASSET)
            .filter(Q(last_seen_at__lt=cutoff) | Q(last_seen_at__isnull=True, created_at__lt=cutoff))
        )


class Item(models.Model):
    """
    One row per individually tracked asset, per stock line or per software licence.

    Status and stock quantities are only changed through the functions in
    inventory/services.py and circulation/services.py.
    """

    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name="items")
    category = models.ForeignKey(Category, on_delete=models.PROTECT, related_name="items")
    kind = models.CharField(max_length=10, choices=Kind.choices, default=Kind.ASSET)
    name = models.CharField(max_length=200)
    tag = models.CharField(
        max_length=30,
        unique=True,
        blank=True,
        help_text="Asset tag printed on the label. Leave empty to generate one (e.g. IT-00042).",
    )
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.AVAILABLE, db_index=True)
    condition = models.CharField(max_length=10, choices=Condition.choices, blank=True)
    home_location = models.ForeignKey(
        Location, on_delete=models.SET_NULL, null=True, blank=True, related_name="items"
    )
    specs = models.JSONField(default=dict, blank=True)

    manufacturer = models.CharField(max_length=100, blank=True)
    model_number = models.CharField("model", max_length=100, blank=True)
    supplier = models.CharField(max_length=150, blank=True)
    purchase_date = models.DateField(null=True, blank=True)
    purchase_cost = models.DecimalField(**MONEY, null=True, blank=True)
    notes = models.TextField(blank=True)

    # Assets
    serial_number = models.CharField(max_length=100, blank=True, db_index=True)
    mac_address = models.CharField(
        "MAC ID",
        max_length=17,
        blank=True,
        db_index=True,
        help_text="Network (Wi-Fi / Ethernet) address, e.g. 3C:22:FB:1A:2B:4C.",
    )

    # Stock
    unit = models.CharField(max_length=20, blank=True, help_text="e.g. each, box, mL, g, ream")
    reorder_level = models.DecimalField(
        **QTY, null=True, blank=True, help_text="Show as low stock at or below this quantity."
    )

    # Licences
    seat_count = models.PositiveIntegerField(
        null=True, blank=True, help_text="Number of seats. Empty means unlimited / site licence."
    )
    license_key = models.CharField(max_length=200, blank=True)
    expires_on = models.DateField(null=True, blank=True)

    # Lifecycle
    disposed_on = models.DateField(null=True, blank=True)
    disposal_method = models.CharField(max_length=20, choices=DisposalMethod.choices, blank=True)
    disposal_note = models.TextField(blank=True)
    last_seen_at = models.DateTimeField(null=True, blank=True)
    label_printed_at = models.DateTimeField(null=True, blank=True)

    search_text = models.TextField(blank=True, editable=False)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    history = HistoricalRecords(excluded_fields=["search_text", "updated_at", "label_printed_at"])

    objects = ItemQuerySet.as_manager()

    class Meta:
        ordering = ["tag"]
        indexes = [models.Index(fields=["department", "kind", "status"])]

    def __str__(self):
        return f"{self.tag} · {self.name}"

    def get_absolute_url(self):
        return reverse("inventory:item_detail", args=[self.pk])

    @property
    def qr_url(self):
        return f"{settings.SITE_URL}/t/{self.tag}"

    @property
    def is_asset(self):
        return self.kind == Kind.ASSET

    @property
    def is_stock(self):
        return self.kind == Kind.STOCK

    @property
    def is_license(self):
        return self.kind == Kind.LICENSE

    @property
    def is_disposed(self):
        return self.status == Status.DISPOSED

    def current_on_hand(self):
        if hasattr(self, "on_hand"):
            return self.on_hand
        return self.lots.aggregate(total=Sum("quantity"))["total"] or Decimal("0")

    def is_low_stock(self):
        return (
            self.is_stock and self.reorder_level is not None and self.current_on_hand() <= self.reorder_level
        )

    def seats_used(self):
        return self.checkouts.filter(returned_at__isnull=True).count()

    def seats_free(self):
        if self.seat_count is None:
            return None
        return max(self.seat_count - self.seats_used(), 0)

    def spec_items(self):
        """(label, value) pairs for the category's custom fields, in definition order."""
        pairs = []
        defs = self.category.custom_fields if self.category_id else []
        known = set()
        for spec in defs:
            known.add(spec["key"])
            value = self.specs.get(spec["key"])
            if value not in (None, ""):
                if spec.get("type") == "bool":
                    value = "Yes" if value else "No"
                pairs.append((spec.get("label") or spec["key"], value))
        for key, value in self.specs.items():
            if key not in known and value not in (None, ""):
                pairs.append((key, value))
        return pairs

    def clean(self):
        errors = {}
        if self.category_id and self.department_id:
            if self.category.department_id not in (None, self.department_id):
                errors["category"] = "This category belongs to another department."
        if self.pk:
            original_kind = Item.objects.filter(pk=self.pk).values_list("kind", flat=True).first()
            if original_kind and original_kind != self.kind:
                errors["kind"] = "The kind of an item cannot be changed after it is created."
        if self.tag:
            self.tag = normalize_tag(self.tag)
            clash = Item.objects.filter(tag__iexact=self.tag).exclude(pk=self.pk)
            if clash.exists():
                errors["tag"] = "Another item already uses this tag."
        if self.mac_address:
            mac = normalize_mac(self.mac_address)
            if mac:
                self.mac_address = mac
            else:
                errors["mac_address"] = "Enter 12 hex digits, e.g. 3C:22:FB:1A:2B:4C."
        if errors:
            raise ValidationError(errors)

    def build_search_text(self):
        parts = [
            self.tag,
            self.name,
            self.serial_number,
            self.mac_address,
            self.mac_address.replace(":", ""),
            self.manufacturer,
            self.model_number,
            self.supplier,
            self.category.name if self.category_id else "",
            *(str(v) for v in (self.specs or {}).values() if v not in (None, "")),
        ]
        return " ".join(p for p in parts if p).lower()

    def save(self, *args, **kwargs):
        if self.tag:
            self.tag = normalize_tag(self.tag)
        else:
            self.tag = allocate_tag(self.department)
        if not self.unit and self.kind == Kind.STOCK:
            self.unit = (self.category.default_unit if self.category_id else "") or "each"
        self.search_text = self.build_search_text()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            kwargs["update_fields"] = {*update_fields, "search_text", "updated_at"}
        super().save(*args, **kwargs)


def normalize_tag(tag):
    return tag.strip().upper()


def normalize_mac(value):
    """'3c-22-fb-1a-2b-4c', '3C22.FB1A.2B4C' etc. → '3C:22:FB:1A:2B:4C'; None if not a MAC address."""
    digits = re.sub(r"[\s:.\-]", "", value or "").upper()
    if not re.fullmatch(r"[0-9A-F]{12}", digits):
        return None
    return ":".join(digits[i : i + 2] for i in range(0, 12, 2))


def allocate_tag(department):
    """Next free tag for a department, e.g. SCI-00042. Safe under concurrent use."""
    with transaction.atomic():
        dept = Department.objects.select_for_update().get(pk=department.pk)
        number = dept.next_tag_number
        while True:
            tag = f"{dept.code}-{number:05d}"
            number += 1
            if not Item.objects.filter(tag__iexact=tag).exists():
                break
        Department.objects.filter(pk=dept.pk).update(next_tag_number=number)
    return tag


# ---------------------------------------------------------------------------
# Stock
# ---------------------------------------------------------------------------


class StockLotQuerySet(ScopedQuerySet):
    dept_path = "item__department"

    def with_stock(self):
        return self.filter(quantity__gt=0)

    def expiring(self, today, days):
        """Lots with stock that have expired or will expire within ``days``."""
        return (
            self.with_stock()
            .filter(expiry_date__isnull=False, expiry_date__lte=today + timedelta(days=days))
            .exclude(item__status=Status.DISPOSED)
        )


class StockLot(models.Model):
    """A quantity of a stock item: one delivery/batch, or the amount kept in one room."""

    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="lots")
    lot_number = models.CharField("lot / batch", max_length=60, blank=True)
    quantity = models.DecimalField(**QTY, default=Decimal("0"))
    expiry_date = models.DateField(null=True, blank=True)
    location = models.ForeignKey(
        Location, on_delete=models.SET_NULL, null=True, blank=True, related_name="lots"
    )
    received_on = models.DateField(default=timezone.localdate, null=True, blank=True)
    unit_cost = models.DecimalField(**MONEY, null=True, blank=True)
    supplier = models.CharField(max_length=150, blank=True)
    history = HistoricalRecords()

    objects = StockLotQuerySet.as_manager()

    class Meta:
        ordering = [F("expiry_date").asc(nulls_last=True), "received_on", "pk"]
        constraints = [
            models.CheckConstraint(condition=Q(quantity__gte=0), name="stocklot_quantity_not_negative"),
        ]

    def __str__(self):
        label = self.lot_number or f"Lot {self.pk}"
        return f"{label} ({self.quantity.normalize():f} {self.item.unit})"

    def is_expired(self, today=None):
        today = today or timezone.localdate()
        return self.expiry_date is not None and self.expiry_date < today


class Reason(models.TextChoices):
    RECEIVE = "receive", "Received"
    USE = "use", "Used"
    LEND = "lend", "Lent out"
    RETURN = "return", "Returned"
    ADJUST = "adjust", "Adjusted (count)"
    WRITE_OFF = "write_off", "Written off"


class StockMovementQuerySet(ScopedQuerySet):
    dept_path = "item__department"


class StockMovement(models.Model):
    """Append-only record of every change to a stock quantity."""

    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="movements")
    lot = models.ForeignKey(
        StockLot, on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    delta = models.DecimalField(**QTY)
    reason = models.CharField(max_length=20, choices=Reason.choices)
    checkout = models.ForeignKey(
        "circulation.Checkout", on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    stocktake = models.ForeignKey(
        "stocktake.StockTake", on_delete=models.SET_NULL, null=True, blank=True, related_name="movements"
    )
    note = models.CharField(max_length=255, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    created_at = models.DateTimeField(default=timezone.now, db_index=True)

    objects = StockMovementQuerySet.as_manager()

    class Meta:
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"{self.get_reason_display()} {self.delta:+f} {self.item.unit} of {self.item}"


# ---------------------------------------------------------------------------
# Maintenance & attachments
# ---------------------------------------------------------------------------


class MaintenanceKind(models.TextChoices):
    REPAIR = "repair", "Repair"
    SERVICE = "service", "Scheduled service"
    INSPECTION = "inspection", "Inspection / safety check"


class MaintenanceStatus(models.TextChoices):
    OPEN = "open", "Reported"
    IN_PROGRESS = "in_progress", "In progress"
    WAITING_PARTS = "waiting_parts", "Waiting for parts"
    DONE = "done", "Done"
    NOT_REPAIRABLE = "not_repairable", "Not repairable"


OPEN_MAINTENANCE = [MaintenanceStatus.OPEN, MaintenanceStatus.IN_PROGRESS, MaintenanceStatus.WAITING_PARTS]


class MaintenanceQuerySet(ScopedQuerySet):
    dept_path = "item__department"

    def open(self):
        return self.filter(status__in=OPEN_MAINTENANCE)


class MaintenanceRecord(models.Model):
    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="maintenance")
    kind = models.CharField(max_length=20, choices=MaintenanceKind.choices, default=MaintenanceKind.REPAIR)
    problem = models.TextField("problem / work needed")
    status = models.CharField(
        max_length=20, choices=MaintenanceStatus.choices, default=MaintenanceStatus.OPEN
    )
    out_of_service = models.BooleanField(
        default=True, help_text="The item cannot be used or lent until this is closed."
    )
    vendor = models.CharField(max_length=150, blank=True)
    cost = models.DecimalField(**MONEY, null=True, blank=True)
    reported_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    reported_at = models.DateTimeField(default=timezone.now)
    completed_on = models.DateField(null=True, blank=True)
    resolution = models.TextField(blank=True)
    history = HistoricalRecords()

    objects = MaintenanceQuerySet.as_manager()

    class Meta:
        ordering = ["-reported_at", "-pk"]

    def __str__(self):
        return f"{self.get_kind_display()} — {self.item}"

    @property
    def is_open(self):
        return self.status in OPEN_MAINTENANCE


class AttachmentKind(models.TextChoices):
    PHOTO = "photo", "Photo"
    INVOICE = "invoice", "Invoice / receipt"
    MANUAL = "manual", "Manual"
    SDS = "sds", "Safety data sheet"
    OTHER = "other", "Other"


def attachment_path(instance, filename):
    return f"attachments/{instance.item_id}/{uuid.uuid4().hex}/{get_valid_filename(filename)}"


class AttachmentQuerySet(ScopedQuerySet):
    dept_path = "item__department"


class Attachment(models.Model):
    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="attachments")
    file = models.FileField(upload_to=attachment_path)
    kind = models.CharField(max_length=10, choices=AttachmentKind.choices, default=AttachmentKind.OTHER)
    title = models.CharField(max_length=150, blank=True)
    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    uploaded_at = models.DateTimeField(default=timezone.now)

    objects = AttachmentQuerySet.as_manager()

    class Meta:
        ordering = ["-uploaded_at"]

    def __str__(self):
        return self.title or self.filename

    @property
    def filename(self):
        return self.file.name.rsplit("/", 1)[-1]
