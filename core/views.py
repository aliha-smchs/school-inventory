from urllib.parse import urlencode

from django.contrib import messages
from django.core.paginator import Paginator
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from accounts.models import Role
from circulation.models import Person
from inventory.models import Item, normalize_mac
from reports import charts, queries

from .scan import extract_tag


@require_GET
def dashboard(request):
    user = request.user
    today = timezone.localdate()
    departments = list(queries.departments(user))
    counts = queries.dashboard_counts(user, today)
    context = {
        "today": today,
        "stats": queries.dashboard_stats(user, today),
        "bars": charts.activity_bars(queries.monthly_activity(user, today)),
        "donut": charts.donut(queries.distribution(user)),
        "transactions": queries.recent_transactions(user, limit=6),
        "low_stock": queries.low_stock(user)[:6],
        "overdue": queries.overdue_checkouts(user, today)[:6],
        "expiring": queries.expiring_lots(user, today)[:6],
        "department_rows": [{"department": d, "counts": counts[d.pk]} for d in departments]
        if len(departments) > 1
        else [],
        "no_departments": not departments,
    }
    return render(request, "core/dashboard.html", context)


ACTIVITY_KINDS = {"loan": "Loans", "return": "Returns", "stock": "Stock movements"}


@require_GET
def activity(request):
    """Everything that happened recently: loans, returns, stock in/out."""
    kind = request.GET.get("kind")
    kind = kind if kind in ACTIVITY_KINDS else None
    events = queries.recent_transactions(request.user, limit=500, kind=kind)
    page = Paginator(events, 50).get_page(request.GET.get("page"))
    return render(request, "core/activity.html", {"page": page, "kind": kind, "kinds": ACTIVITY_KINDS})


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
    a MAC ID, a borrower's ID number; otherwise falls back to a normal item search.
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
    mac = normalize_mac(code)
    by_mac = list(items.filter(mac_address=mac)[:2]) if mac else []
    if len(by_mac) == 1:
        return redirect(by_mac[0])

    if user.has_role_anywhere(Role.STAFF):
        people = list(Person.objects.for_user(user).filter(external_id__iexact=code)[:2])
        if len(people) == 1:
            return redirect(people[0])

    if not items.search(code).exists() and not by_serial and not by_mac:
        messages.info(request, f"Nothing matched “{code}”.")
    return redirect(f"{reverse('inventory:item_list')}?{urlencode({'q': code})}")
