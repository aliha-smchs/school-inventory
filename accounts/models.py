from django.contrib.auth.models import AbstractUser
from django.db import models
from django.utils.functional import cached_property
from simple_history.models import HistoricalRecords


class Role(models.IntegerChoices):
    VIEWER = 10, "Viewer"
    STAFF = 20, "Staff"
    HEAD = 30, "Head of department"


class DepartmentQuerySet(models.QuerySet):
    def active(self):
        return self.filter(is_active=True)

    def for_user(self, user, min_role=Role.VIEWER):
        if not getattr(user, "is_authenticated", False) or not user.is_active:
            return self.none()
        if user.is_superuser:
            return self
        return self.filter(pk__in=user.dept_ids(min_role))


class Department(models.Model):
    code = models.CharField(
        max_length=8,
        unique=True,
        help_text="Short code used as the asset tag prefix, e.g. IT or SCI. "
        "Do not change it once labels are printed.",
    )
    name = models.CharField(max_length=100, unique=True)
    is_active = models.BooleanField(default=True)
    next_tag_number = models.PositiveIntegerField(
        default=1, help_text="Number used for the next automatically generated asset tag."
    )
    history = HistoricalRecords(excluded_fields=["next_tag_number"])

    objects = DepartmentQuerySet.as_manager()

    class Meta:
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        self.code = self.code.strip().upper()
        super().save(*args, **kwargs)


class User(AbstractUser):
    departments = models.ManyToManyField(Department, through="Membership", related_name="members", blank=True)

    @cached_property
    def dept_roles(self) -> dict[int, int]:
        """Map of department id -> role for this user's active departments."""
        return dict(self.memberships.filter(department__is_active=True).values_list("department_id", "role"))

    def dept_ids(self, min_role=Role.VIEWER) -> list[int]:
        return [dept_id for dept_id, role in self.dept_roles.items() if role >= min_role]

    def has_role(self, department_id, min_role=Role.VIEWER) -> bool:
        if not self.is_active:
            return False
        if self.is_superuser:
            return True
        return self.dept_roles.get(department_id, 0) >= min_role

    def has_role_anywhere(self, min_role=Role.VIEWER) -> bool:
        return self.is_superuser or bool(self.dept_ids(min_role))

    def role_in(self, department_id):
        if self.is_superuser:
            return Role.HEAD
        role = self.dept_roles.get(department_id)
        return Role(role) if role else None

    def clear_role_cache(self):
        self.__dict__.pop("dept_roles", None)


class Membership(models.Model):
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="memberships")
    department = models.ForeignKey(Department, on_delete=models.CASCADE, related_name="memberships")
    role = models.IntegerField(choices=Role.choices, default=Role.STAFF)
    history = HistoricalRecords()

    class Meta:
        ordering = ["department__name"]
        constraints = [
            models.UniqueConstraint(fields=["user", "department"], name="unique_membership"),
        ]

    def __str__(self):
        return f"{self.user} — {self.department} ({self.get_role_display()})"
