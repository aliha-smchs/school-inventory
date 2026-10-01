"""One merged, newest-first timeline of everything that happened to an item."""

from dataclasses import dataclass
from datetime import date, datetime

from django.db import models
from django.utils import timezone
from django.utils.formats import date_format

from .models import Item
from .templatetags.inventory_tags import qty

# Fields whose values only staff may see (mirrors the perms.edit gate on the item page).
SECRET_FIELDS = {"license_key"}


@dataclass
class Event:
    when: datetime
    who: str
    title: str
    details: list[str]
    kind: str  # change | loan | stock | maintenance


def _who(user):
    if user is None:
        return "system"
    return user.get_full_name() or user.username


def _display(field, value):
    if value in (None, ""):
        return "—"
    if isinstance(field, models.ForeignKey):
        obj = field.related_model._default_manager.filter(pk=value).first()
        return str(obj) if obj else f"#{value}"
    if field.choices:
        return dict(field.flatchoices).get(value, value)
    if isinstance(value, datetime):
        return date_format(timezone.localtime(value), "M j, Y H:i")
    if isinstance(value, date):
        return date_format(value, "M j, Y")
    if isinstance(field, models.JSONField) and isinstance(value, dict):
        return ", ".join(f"{k}: {v}" for k, v in value.items()) or "—"
    return str(value)


def _history_events(item, show_secrets):
    records = list(item.history.all().select_related("history_user").order_by("history_date", "history_id"))
    events = []
    previous = None
    for record in records:
        details = []
        if record.history_type == "+":
            title = "Created"
        elif record.history_type == "-":
            title = "Deleted"
        else:
            title = "Changed"
            if previous is not None:
                delta = record.diff_against(previous)
                for change in delta.changes:
                    field = Item._meta.get_field(change.field)
                    if change.field in SECRET_FIELDS and not show_secrets:
                        details.append(f"{field.verbose_name.capitalize()} changed")
                        continue
                    details.append(
                        f"{field.verbose_name.capitalize()}: {_display(field, change.old)} → "
                        f"{_display(field, change.new)}"
                    )
        if record.history_change_reason:
            title = record.history_change_reason
        if record.history_type == "~" and not details and not record.history_change_reason:
            previous = record
            continue
        events.append(Event(record.history_date, _who(record.history_user), title, details, "change"))
        previous = record
    return events


def _loan_events(item):
    events = []
    for co in item.checkouts.select_related("person", "location", "checked_out_by", "returned_by"):
        amount = f"{qty(co.quantity)} {item.unit} " if item.is_stock else ""
        due = f" (due {co.due_on:%b %-d, %Y})" if co.due_on else ""
        events.append(
            Event(
                co.checked_out_at,
                _who(co.checked_out_by),
                f"Lent {amount}to {co.borrower}{due}",
                [co.note] if co.note else [],
                "loan",
            )
        )
        if co.returned_at:
            details = [co.return_note] if co.return_note else []
            if co.lost_quantity:
                details.append(f"Not returned / lost: {qty(co.lost_quantity)}")
            events.append(
                Event(co.returned_at, _who(co.returned_by), f"Returned by {co.borrower}", details, "loan")
            )
    return events


def _stock_events(item):
    events = []
    for mv in item.movements.select_related("created_by", "lot").exclude(reason__in=["lend", "return"]):
        lot = f" · {mv.lot.lot_number}" if mv.lot and mv.lot.lot_number else ""
        events.append(
            Event(
                mv.created_at,
                _who(mv.created_by),
                f"{mv.get_reason_display()} {qty(mv.delta)} {item.unit}{lot}",
                [mv.note] if mv.note else [],
                "stock",
            )
        )
    return events


def _maintenance_events(item):
    events = []
    for rec in item.maintenance.select_related("reported_by"):
        events.append(
            Event(
                rec.reported_at,
                _who(rec.reported_by),
                f"{rec.get_kind_display()} reported",
                [rec.problem],
                "maintenance",
            )
        )
    return events


def item_timeline(item, limit=200, *, show_secrets=False):
    events = (
        _history_events(item, show_secrets)
        + _loan_events(item)
        + _stock_events(item)
        + _maintenance_events(item)
    )
    events.sort(key=lambda e: e.when, reverse=True)
    return events[:limit]
