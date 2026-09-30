from decimal import Decimal

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from simple_history.models import HistoricalRecords

from accounts.models import Role
from accounts.scoping import ScopedQuerySet
from inventory.models import QTY, Condition, Item, Location


class PersonKind(models.TextChoices):
    STAFF = "staff", "Staff"
    STUDENT = "student", "Student"


class PersonQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def for_user(self, user, min_role=Role.STAFF):
        """Borrowers are school-wide, but only staff-level users may see student details."""
        if not getattr(user, "is_authenticated", False) or not user.is_active:
            return self.none()
        if user.has_role_anywhere(min_role):
            return self
        return self.none()

    def search(self, query):
        qs = self
        for term in query.split():
            qs = qs.filter(
                Q(first_name__icontains=term)
                | Q(last_name__icontains=term)
                | Q(external_id__iexact=term)
                | Q(class_group__iexact=term)
                | Q(email__icontains=term)
            )
        return qs


class Person(models.Model):
    """Someone who can borrow items: a member of staff or a student. Not necessarily an app user."""

    kind = models.CharField(max_length=10, choices=PersonKind.choices, default=PersonKind.STUDENT)
    external_id = models.CharField(
        "ID number", max_length=50, blank=True, help_text="Student or staff number (as on the ID card)."
    )
    first_name = models.CharField(max_length=100)
    last_name = models.CharField(max_length=100)
    email = models.EmailField(blank=True)
    grade = models.CharField("grade / year", max_length=20, blank=True)
    class_group = models.CharField("class / homeroom", max_length=50, blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="person"
    )
    history = HistoricalRecords()

    objects = PersonQuerySet.as_manager()

    class Meta:
        ordering = ["last_name", "first_name"]
        verbose_name_plural = "people"
        constraints = [
            models.UniqueConstraint(
                fields=["kind", "external_id"], condition=~Q(external_id=""), name="unique_person_external_id"
            ),
        ]

    def __str__(self):
        suffix = f" ({self.external_id})" if self.external_id else ""
        return f"{self.full_name}{suffix}"

    @property
    def full_name(self):
        return f"{self.first_name} {self.last_name}".strip()

    def get_absolute_url(self):
        return reverse("circulation:person_detail", args=[self.pk])


class CheckoutQuerySet(ScopedQuerySet):
    dept_path = "item__department"

    def open(self):
        return self.filter(returned_at__isnull=True)

    def overdue(self, today=None):
        today = today or timezone.localdate()
        return self.open().filter(due_on__lt=today)


class Checkout(models.Model):
    """
    A loan of an asset, a quantity of stock, or a licence seat, to a person or a location.
    Created and closed only through circulation/services.py.
    """

    item = models.ForeignKey(Item, on_delete=models.PROTECT, related_name="checkouts")
    quantity = models.DecimalField(**QTY, default=Decimal("1"))
    person = models.ForeignKey(
        Person, on_delete=models.PROTECT, null=True, blank=True, related_name="checkouts"
    )
    location = models.ForeignKey(
        Location, on_delete=models.PROTECT, null=True, blank=True, related_name="checkouts"
    )
    checked_out_at = models.DateTimeField(default=timezone.now)
    checked_out_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    due_on = models.DateField(null=True, blank=True)
    condition_out = models.CharField(max_length=10, choices=Condition.choices, blank=True)
    note = models.TextField(blank=True)

    returned_at = models.DateTimeField(null=True, blank=True)
    returned_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True, related_name="+"
    )
    returned_quantity = models.DecimalField(**QTY, null=True, blank=True)
    lost_quantity = models.DecimalField(**QTY, default=Decimal("0"))
    condition_in = models.CharField(max_length=10, choices=Condition.choices, blank=True)
    return_note = models.TextField(blank=True)
    history = HistoricalRecords()

    objects = CheckoutQuerySet.as_manager()

    class Meta:
        ordering = ["-checked_out_at", "-pk"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    Q(person__isnull=False, location__isnull=True)
                    | Q(person__isnull=True, location__isnull=False)
                ),
                name="checkout_exactly_one_borrower",
            ),
            models.CheckConstraint(condition=Q(quantity__gt=0), name="checkout_quantity_positive"),
        ]

    def __str__(self):
        return f"{self.item} → {self.borrower}"

    @property
    def borrower(self):
        return self.person or self.location

    @property
    def is_open(self):
        return self.returned_at is None

    def is_overdue(self, today=None):
        today = today or timezone.localdate()
        return self.is_open and self.due_on is not None and self.due_on < today
