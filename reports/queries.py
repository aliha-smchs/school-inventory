"""
Report queries. Pure functions of (user, today, ...) so they are easy to test and
every one of them is scoped to the user's departments.
"""

from collections import defaultdict
from datetime import date, datetime, time, timedelta

from django.conf import settings
from django.db.models import Count, DecimalField, F, Q, Sum, Value
from django.db.models.functions import Coalesce
from django.utils import timezone

from accounts.models import Department
from circulation.models import Checkout
from inventory.models import Item, Kind, MaintenanceRecord, Reason, Status, StockLot, StockMovement


def _today(today):
    return today or timezone.localdate()


def departments(user):
    return Department.objects.for_user(user).active()


def low_stock(user):
    return (
        Item.objects.for_user(user)
        .low_stock()
        .select_related("department", "category", "home_location")
        .order_by("department__name", "name")
    )


def expiring_lots(user, today=None, days=None):
    """Lots with stock left that expired already or expire within ``days``."""
    days = settings.EXPIRY_WARNING_DAYS if days is None else days
    return (
        StockLot.objects.for_user(user)
        .expiring(_today(today), days)
        .select_related("item", "item__department", "location")
        .order_by("expiry_date", "item__name")
    )


def overdue_checkouts(user, today=None):
    return (
        Checkout.objects.for_user(user)
        .overdue(_today(today))
        .select_related("item", "item__department", "person", "location")
        .order_by("due_on")
    )


def open_checkouts(user):
    return (
        Checkout.objects.for_user(user)
        .open()
        .select_related("item", "item__department", "person", "location")
        .order_by("due_on", "-checked_out_at")
    )


def open_maintenance(user):
    return (
        MaintenanceRecord.objects.for_user(user)
        .open()
        .select_related("item", "item__department", "reported_by")
        .order_by("reported_at")
    )


def not_seen(user, today=None, days=None):
    days = settings.NOT_SEEN_DAYS if days is None else days
    today = _today(today)
    cutoff = timezone.make_aware(datetime.combine(today - timedelta(days=days), time.min))
    return (
        Item.objects.for_user(user)
        .not_seen_since(cutoff)
        .exclude(status=Status.CHECKED_OUT)
        .select_related("department", "home_location")
        .order_by(F("last_seen_at").asc(nulls_first=True))
    )


def warranty_expiring(user, today=None, days=None):
    days = settings.WARRANTY_WARNING_DAYS if days is None else days
    today = _today(today)
    return (
        Item.objects.for_user(user)
        .active()
        .filter(warranty_until__gte=today, warranty_until__lte=today + timedelta(days=days))
        .select_related("department")
        .order_by("warranty_until")
    )


def service_due(user, today=None, days=30):
    today = _today(today)
    return (
        Item.objects.for_user(user)
        .active()
        .filter(next_service_due__lte=today + timedelta(days=days))
        .select_related("department", "home_location")
        .order_by("next_service_due")
    )


def licences_expiring(user, today=None, days=None):
    days = settings.EXPIRY_WARNING_DAYS if days is None else days
    today = _today(today)
    return (
        Item.objects.for_user(user)
        .active()
        .filter(kind=Kind.LICENSE, expires_on__lte=today + timedelta(days=days))
        .select_related("department")
        .order_by("expires_on")
    )


def key_register(user):
    """Open loans of items in any 'Keys' category."""
    return open_checkouts(user).filter(item__category__name__icontains="key")


def disposals(user, start=None, end=None):
    qs = Item.objects.for_user(user).filter(status=Status.DISPOSED).select_related("department", "category")
    if start:
        qs = qs.filter(disposed_on__gte=start)
    if end:
        qs = qs.filter(disposed_on__lte=end)
    return qs.order_by("-disposed_on")


def consumption(user, start, end):
    """Stock used, lent-and-lost and written off per item between two dates."""
    return (
        StockMovement.objects.for_user(user)
        .filter(
            created_at__date__gte=start,
            created_at__date__lte=end,
            reason__in=[Reason.USE, Reason.WRITE_OFF],
        )
        .values("item__id", "item__tag", "item__name", "item__unit", "item__department__name", "reason")
        .annotate(total=Sum("delta"))
        .order_by("item__department__name", "item__name")
    )


def department_summary(user):
    """Count and value of active items per department and category."""
    zero = Value(0, output_field=DecimalField(max_digits=12, decimal_places=2))
    rows = (
        Item.objects.for_user(user)
        .active()
        .values("department__name", "category__name", "kind")
        .annotate(
            items=Count("pk"),
            value=Coalesce(Sum("purchase_cost"), zero),
            checked_out=Count("pk", filter=Q(status=Status.CHECKED_OUT)),
            in_repair=Count("pk", filter=Q(status=Status.IN_REPAIR)),
            missing=Count("pk", filter=Q(status=Status.MISSING)),
            poor=Count("pk", filter=Q(condition__in=["poor", "broken"])),
        )
        .order_by("department__name", "category__name")
    )
    return rows


def dashboard_counts(user, today=None):
    """{department_id: {metric: count}} for the dashboard cards."""
    today = _today(today)
    counts = defaultdict(lambda: defaultdict(int))

    def add(metric, qs, path):
        for row in qs.order_by().values(path).annotate(n=Count("pk")):
            counts[row[path]][metric] = row["n"]

    add("total", Item.objects.for_user(user).active(), "department_id")
    add("checked_out", open_checkouts(user), "item__department_id")
    add("overdue", overdue_checkouts(user, today), "item__department_id")
    add("low_stock", Item.objects.for_user(user).low_stock(), "department_id")
    add("expiring", expiring_lots(user, today), "item__department_id")
    add("repairs", open_maintenance(user), "item__department_id")
    add("missing", Item.objects.for_user(user).filter(status=Status.MISSING), "department_id")
    return counts


def recent_activity(user, limit=15):
    return (
        Item.history.filter(department_id__in=departments(user).values("pk"))
        .select_related("history_user")
        .order_by("-history_date")[:limit]
    )


# ---------------------------------------------------------------------------
# Dashboard
# ---------------------------------------------------------------------------


def dashboard_stats(user, today=None):
    today = _today(today)
    items = Item.objects.for_user(user).active()
    total = items.count()
    available = (
        items.filter(status=Status.AVAILABLE)
        .with_on_hand()
        .filter(Q(kind__in=[Kind.ASSET, Kind.LICENSE]) | Q(on_hand__gt=0))
        .count()
    )
    money = DecimalField(max_digits=14, decimal_places=2)
    asset_value = items.exclude(kind=Kind.STOCK).aggregate(v=Sum("purchase_cost"))["v"] or 0
    stock_value = (
        StockLot.objects.for_user(user)
        .filter(item__in=items, unit_cost__isnull=False)
        .aggregate(v=Sum(F("quantity") * F("unit_cost"), output_field=money))["v"]
        or 0
    )
    return {
        "total": total,
        "added_this_month": items.filter(created_at__date__gte=today.replace(day=1)).count(),
        "available": available,
        "available_pct": round(100 * available / total, 1) if total else 0,
        "low_stock": items.low_stock().count(),
        "value": asset_value + stock_value,
    }


def monthly_activity(user, today=None, months=12):
    """Items added and loans made per month, oldest first, for the last ``months`` months."""
    from django.db.models.functions import TruncMonth

    today = _today(today)
    firsts = []
    year, month = today.year, today.month
    for _ in range(months):
        firsts.append(date(year, month, 1))
        year, month = (year, month - 1) if month > 1 else (year - 1, 12)
    firsts.reverse()
    start = firsts[0]

    def per_month(qs, field):
        rows = (
            qs.filter(**{f"{field}__date__gte": start})
            .annotate(m=TruncMonth(field))
            .values("m")
            .annotate(n=Count("pk"))
        )
        return {
            timezone.localtime(r["m"]).date().replace(day=1) if hasattr(r["m"], "tzinfo") else r["m"]: r["n"]
            for r in rows
        }

    added = per_month(Item.objects.for_user(user).order_by(), "created_at")
    lent = per_month(Checkout.objects.for_user(user).order_by(), "checked_out_at")
    return [{"month": m, "added": added.get(m, 0), "lent": lent.get(m, 0)} for m in firsts]


def distribution(user, limit=5):
    """Active items per department (several departments) or per category (one department)."""
    items = Item.objects.for_user(user).active().order_by()
    by_department = departments(user).count() > 1
    field = "department__name" if by_department else "category__name"
    rows = sorted(items.values(field).annotate(n=Count("pk")), key=lambda r: -r["n"])
    slices = [{"label": r[field], "count": r["n"]} for r in rows[:limit]]
    rest = sum(r["n"] for r in rows[limit:])
    if rest:
        slices.append({"label": "Others", "count": rest, "other": True})
    total = sum(s["count"] for s in slices)
    return {"title": "By department" if by_department else "By category", "total": total, "slices": slices}


def recent_transactions(user, limit=6, kind=None):
    """Loans, returns and stock movements merged, newest first."""
    events = []
    fetch = limit * 3
    if kind in (None, "loan"):
        for c in (
            Checkout.objects.for_user(user)
            .select_related("item", "checked_out_by", "person", "location")
            .order_by("-checked_out_at")[:fetch]
        ):
            events.append(
                {
                    "when": c.checked_out_at,
                    "item": c.item,
                    "type": "Loan",
                    "tone": "info",
                    "quantity": c.quantity,
                    "who": c.checked_out_by,
                    "detail": str(c.borrower),
                }
            )
    if kind in (None, "return"):
        for c in (
            Checkout.objects.for_user(user)
            .filter(returned_at__isnull=False)
            .select_related("item", "returned_by", "person", "location")
            .order_by("-returned_at")[:fetch]
        ):
            events.append(
                {
                    "when": c.returned_at,
                    "item": c.item,
                    "type": "Return",
                    "tone": "ok",
                    "quantity": c.returned_quantity or c.quantity,
                    "who": c.returned_by,
                    "detail": str(c.borrower),
                }
            )
    if kind in (None, "stock"):
        labels = {
            Reason.RECEIVE: ("Stock in", "ok"),
            Reason.USE: ("Stock out", "bad"),
            Reason.WRITE_OFF: ("Written off", "bad"),
            Reason.ADJUST: ("Count adjusted", "warn"),
        }
        for mv in (
            StockMovement.objects.for_user(user)
            .exclude(reason__in=[Reason.LEND, Reason.RETURN])
            .select_related("item", "created_by")
            .order_by("-created_at")[:fetch]
        ):
            label, tone = labels.get(mv.reason, (mv.get_reason_display(), ""))
            events.append(
                {
                    "when": mv.created_at,
                    "item": mv.item,
                    "type": label,
                    "tone": tone,
                    "quantity": abs(mv.delta),
                    "who": mv.created_by,
                    "detail": mv.note,
                }
            )
    events.sort(key=lambda e: e["when"], reverse=True)
    return events[:limit]
