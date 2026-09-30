from urllib.parse import urlencode

from django.contrib import messages
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from accounts.models import Role
from circulation.models import Person
from inventory.models import Item
from reports import queries

from .scan import extract_tag


@require_GET
def dashboard(request):
    user = request.user
    today = timezone.localdate()
    counts = queries.dashboard_counts(user, today)
    departments = list(queries.departments(user))
    cards = [{"department": d, "counts": counts[d.pk]} for d in departments]
    context = {
        "cards": cards,
        "overdue": queries.overdue_checkouts(user, today)[:8],
        "expiring": queries.expiring_lots(user, today)[:8],
        "low_stock": queries.low_stock(user)[:8],
        "repairs": queries.open_maintenance(user)[:8],
        "activity": queries.recent_activity(user),
        "today": today,
        "no_departments": not departments,
    }
    return render(request, "core/dashboard.html", context)


@require_GET
def tag_redirect(request, tag):
    """Target of the QR code on every label: /t/<tag>."""
    tag = extract_tag(tag)
    item = Item.objects.for_user(request.user).filter(tag__iexact=tag).first()
    if item:
        return redirect(item)
    other = Item.objects.filter(tag__iexact=tag).select_related("department").first()
    return render(request, "core/not_found.html", {"code": tag, "other": other}, status=404)


@require_GET
def scan(request):
    """
    Where the scan box posts to. Tries, in order: a label URL or tag, a serial number,
    a borrower's ID number; otherwise falls back to a normal item search.
    """
    code = request.GET.get("q", "").strip()
    if not code:
        return redirect("dashboard")
    user = request.user
    items = Item.objects.for_user(user)

    tag = extract_tag(code)
    item = items.filter(tag__iexact=tag).first()
    if item:
        return redirect(item)
    if "/t/" in code or Item.objects.filter(tag__iexact=tag).exists():
        return tag_redirect(request, tag)

    by_serial = list(items.filter(serial_number__iexact=code).exclude(serial_number="")[:2])
    if len(by_serial) == 1:
        return redirect(by_serial[0])

    if user.has_role_anywhere(Role.STAFF):
        people = list(Person.objects.for_user(user).filter(external_id__iexact=code)[:2])
        if len(people) == 1:
            return redirect(people[0])

    if not items.search(code).exists() and not by_serial:
        messages.info(request, f"Nothing matched “{code}”.")
    return redirect(f"{reverse('inventory:item_list')}?{urlencode({'q': code})}")
