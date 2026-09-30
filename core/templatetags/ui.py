from django import template
from django.utils.html import format_html
from django.utils.safestring import mark_safe

from accounts.models import Role
from core.icons import ICONS

register = template.Library()


@register.simple_tag
def icon(name, size=18, cls=""):
    """Inline Lucide icon: {% icon "package" 20 "text-blue" %}."""
    body = ICONS.get(name)
    if body is None:
        raise template.TemplateSyntaxError(f"Unknown icon '{name}' (add it to core/icons.py)")
    return format_html(
        '<svg class="icon {}" width="{}" height="{}" viewBox="0 0 24 24" fill="none" stroke="currentColor" '
        'stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">{}</svg>',
        cls,
        size,
        size,
        mark_safe(body),  # noqa: S308 - vendored constant
    )


@register.filter
def initials(user):
    name = user.get_full_name() or user.username
    parts = [p for p in name.replace("_", " ").split() if p]
    return "".join(p[0] for p in parts[:2]).upper() or "?"


@register.filter
def role_label(user):
    """'Admin', 'Head · Science', 'Staff · 2 departments'."""
    if user.is_superuser:
        return "Admin"
    memberships = list(user.memberships.select_related("department").filter(department__is_active=True))
    if not memberships:
        return "No department"
    top = max(m.role for m in memberships)
    label = {Role.HEAD: "Head", Role.STAFF: "Staff", Role.VIEWER: "Viewer"}[Role(top)]
    if len(memberships) == 1:
        return f"{label} · {memberships[0].department.name}"
    return f"{label} · {len(memberships)} departments"


@register.simple_tag(takes_context=True)
def page_links(context, page):
    """[(label, url_or_None, is_current)] for a compact pager: 1 … 4 5 6 … 12."""
    params = context["request"].GET.copy()
    links = []
    for number in page.paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1):
        if number == page.paginator.ELLIPSIS:
            links.append((number, None, False))
            continue
        params["page"] = number
        links.append((number, f"?{params.urlencode()}", number == page.number))
    return links
