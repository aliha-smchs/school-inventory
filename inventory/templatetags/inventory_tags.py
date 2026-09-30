from datetime import date, datetime
from decimal import Decimal

import segno
from django import template
from django.utils import timezone
from django.utils.formats import date_format
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from inventory.models import Status

register = template.Library()

STATUS_CLASS = {
    Status.AVAILABLE: "ok",
    Status.CHECKED_OUT: "info",
    Status.IN_REPAIR: "warn",
    Status.MISSING: "bad",
    Status.DISPOSED: "muted",
}


@register.simple_tag
def qr_svg(item, scale=4, border=1):
    """Inline SVG QR code pointing at the item's /t/<tag> URL (built from SITE_URL)."""
    qr = segno.make(item.qr_url, error="m", micro=False)
    return mark_safe(qr.svg_inline(scale=scale, border=border, omitsize=True, svgclass="qr"))  # noqa: S308


@register.simple_tag
def status_badge(item):
    return format_html(
        '<span class="pill {}">{}</span>', STATUS_CLASS.get(item.status, ""), item.get_status_display()
    )


@register.filter
def qty(value):
    """Show 12.500 as 12.5 and 3.000 as 3."""
    if value in (None, ""):
        return ""
    value = Decimal(value).normalize()
    return f"{value:f}"


@register.filter
def days_until(value):
    if not value:
        return None
    return (value - timezone.localdate()).days


@register.filter
def get_item(mapping, key):
    return mapping.get(key) if mapping else None


@register.simple_tag(takes_context=True)
def querystring_with(context, **kwargs):
    """Current GET parameters with some replaced (used by pagination)."""
    params = context["request"].GET.copy()
    for key, value in kwargs.items():
        if value in (None, ""):
            params.pop(key, None)
        else:
            params[key] = value
    return f"?{params.urlencode()}" if params else "?"


@register.filter
def cell(value):
    """Format a report cell: dates as 'Mar 3, 2026', decimals without trailing zeros."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return date_format(timezone.localtime(value) if timezone.is_aware(value) else value, "M j, Y H:i")
    if isinstance(value, date):
        return date_format(value, "M j, Y")
    if isinstance(value, Decimal):
        return qty(value)
    return value


@register.filter
def who(user):
    """A user's display name ('system' for changes made by scripts)."""
    if user is None:
        return "system"
    return user.get_full_name() or user.username
