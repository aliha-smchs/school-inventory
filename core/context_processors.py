from django.conf import settings

from accounts.models import Role


def site(request):
    user = getattr(request, "user", None)
    context = {
        "SCHOOL_NAME": settings.SCHOOL_NAME,
        "SITE_URL": settings.SITE_URL,
        "CURRENCY": settings.CURRENCY_SYMBOL,
    }
    if user is not None and user.is_authenticated:
        context["nav"] = {
            "staff": user.has_role_anywhere(Role.STAFF),
            "head": user.has_role_anywhere(Role.HEAD),
            "admin": user.is_superuser,
        }
        context["alerts"] = _alerts(request)
    return context


def _alerts(request):
    """Counts behind the bell in the top bar. Skipped for htmx partials."""
    if getattr(request, "htmx", False):
        return None
    from reports import queries

    user = request.user
    items = [
        ("Overdue loans", queries.overdue_checkouts(user).count(), "/loans/?show=overdue", "clock-alert"),
        ("Low stock", queries.low_stock(user).count(), "/reports/low-stock/", "package-minus"),
        ("Expired / expiring stock", queries.expiring_lots(user).count(), "/reports/expiring/", "hourglass"),
        ("Open repairs", queries.open_maintenance(user).count(), "/reports/repairs/", "wrench"),
    ]
    rows = [{"label": label, "count": n, "url": url, "icon": icon} for label, n, url, icon in items if n]
    return {"rows": rows, "total": sum(r["count"] for r in rows), "overdue": items[0][1]}
