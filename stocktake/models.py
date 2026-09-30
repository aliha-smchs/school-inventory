from django.conf import settings
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from accounts.models import Department
from accounts.scoping import ScopedQuerySet
from inventory.models import QTY, Item, Location


class StockTakeQuerySet(ScopedQuerySet):
    dept_path = "department"

    def open(self):
        return self.filter(closed_at__isnull=True)


class StockTake(models.Model):
    """A physical count / audit of one department's items, optionally limited to one location."""

    department = models.ForeignKey(Department, on_delete=models.PROTECT, related_name="stocktakes")
    title = models.CharField(max_length=150)
    location = models.ForeignKey(
        Location,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        help_text="Only count items kept in this location. Leave empty for the whole department.",
    )
    started_at = models.DateTimeField(default=timezone.now)
    started_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    closed_at = models.DateTimeField(null=True, blank=True)
    closed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    note = models.TextField(blank=True)

    objects = StockTakeQuerySet.as_manager()

    class Meta:
        ordering = ["-started_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["department"],
                condition=Q(closed_at__isnull=True),
                name="one_open_stocktake_per_department",
            ),
        ]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("stocktake:detail", args=[self.pk])

    @property
    def is_open(self):
        return self.closed_at is None


class StockTakeLineQuerySet(ScopedQuerySet):
    dept_path = "stocktake__department"


class StockTakeLine(models.Model):
    stocktake = models.ForeignKey(StockTake, on_delete=models.CASCADE, related_name="lines")
    item = models.ForeignKey(Item, on_delete=models.CASCADE, related_name="stocktake_lines")
    expected_quantity = models.DecimalField(**QTY)
    counted_quantity = models.DecimalField(**QTY, null=True, blank=True)
    verified_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    found_location = models.ForeignKey(
        Location, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    unexpected = models.BooleanField(default=False, help_text="Found during the count but not on the list.")
    note = models.CharField(max_length=255, blank=True)

    objects = StockTakeLineQuerySet.as_manager()

    class Meta:
        ordering = ["item__tag"]
        constraints = [
            models.UniqueConstraint(fields=["stocktake", "item"], name="unique_stocktake_line"),
        ]

    def __str__(self):
        return f"{self.stocktake}: {self.item}"

    @property
    def is_verified(self):
        return self.verified_at is not None

    @property
    def difference(self):
        if self.counted_quantity is None:
            return None
        return self.counted_quantity - self.expected_quantity
