"""
Department scoping: the one place that decides which rows a user may see or change.

Every model that belongs to a department uses a ScopedQuerySet (directly or via a
subclass that sets ``dept_path``), and every view fetches objects through
``for_user()`` or ``get_scoped_object()``. Objects outside the user's departments
raise 404 so other departments' data is never revealed; objects the user can see
but not change raise 403.
"""

from django.core.exceptions import PermissionDenied
from django.db import models
from django.shortcuts import get_object_or_404

from .models import Role


class ScopedQuerySet(models.QuerySet):
    #: Lookup path from this model to its Department.
    dept_path = "department"

    def for_user(self, user, min_role=Role.VIEWER):
        if not getattr(user, "is_authenticated", False) or not user.is_active:
            return self.none()
        if user.is_superuser:
            return self
        return self.filter(**{f"{self.dept_path}__in": user.dept_ids(min_role)})


def department_id_of(obj):
    """Follow a model's dept_path (e.g. "item__department") to its department id."""
    *hops, last = type(obj).objects.all().dept_path.split("__")
    value = obj
    for hop in hops:
        value = getattr(value, hop)
    return getattr(value, f"{last}_id")


def get_scoped_object(queryset_or_model, user, min_role=Role.VIEWER, **lookup):
    """
    Fetch one object the user may act on.

    404 if the object is outside every department the user belongs to;
    403 if it is visible but the user's role there is below ``min_role``.
    """
    qs = queryset_or_model
    if isinstance(qs, type):
        qs = qs.objects.all()
    obj = get_object_or_404(qs.for_user(user, Role.VIEWER), **lookup)
    if min_role > Role.VIEWER and not user.has_role(department_id_of(obj), min_role):
        raise PermissionDenied
    return obj


def require_role(user, department_id, min_role):
    """Defence in depth for service functions."""
    if user is None or not user.has_role(department_id, min_role):
        raise PermissionDenied


class RoleFlags:
    """What the user may do in one department; handy in templates (perms.edit, perms.manage)."""

    def __init__(self, user, department_id):
        self.view = user.has_role(department_id, Role.VIEWER)
        self.edit = user.has_role(department_id, Role.STAFF)
        self.manage = user.has_role(department_id, Role.HEAD)
