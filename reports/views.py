from collections.abc import Callable
from dataclasses import dataclass
from datetime import date, timedelta

from django.http import Http404
from django.shortcuts import render
from django.utils import timezone
from django.views.decorators.http import require_GET

from core.dataio.tabular import table_response
from inventory.models import MaintenanceKind
from inventory.templatetags.inventory_tags import qty

from . import queries


@dataclass
class Report:
    title: str
    description: str
    build: Callable  # (request, today, start, end) -> (headers, rows); a row is (cells, url)
    dated: bool = False
    icon: str = "file-text"


def _item_url(item):
    return item.get_absolute_url()


def summary(request, today, start, end):
    headers = [
        "Department",
        "Category",
        "Kind",
        "Items",
        "Purchase value",
        "Checked out",
        "In repair",
        "Missing",
        "Poor / broken",
    ]
    rows = [
        (
            [
                r["department__name"],
                r["category__name"],
                r["kind"],
                r["items"],
                r["value"],
                r["checked_out"],
                r["in_repair"],
                r["missing"],
                r["poor"],
            ],
            None,
        )
        for r in queries.department_summary(request.user)
    ]
    return headers, rows


def low_stock(request, today, start, end):
    headers = ["Tag", "Item", "Department", "On hand", "Reorder at", "Unit", "Location"]
    rows = [
        (
            [
                i.tag,
                i.name,
                i.department.code,
                i.on_hand,
                i.reorder_level,
                i.unit,
                i.home_location.name if i.home_location else "",
            ],
            _item_url(i),
        )
        for i in queries.low_stock(request.user)
    ]
    return headers, rows


def expiring(request, today, start, end):
    headers = ["Tag", "Item", "Department", "Lot", "Quantity", "Expires", "Days left", "Location"]
    rows = [
        (
            [
                lot.item.tag,
                lot.item.name,
                lot.item.department.code,
                lot.lot_number,
                f"{qty(lot.quantity)} {lot.item.unit}",
                lot.expiry_date,
                (lot.expiry_date - today).days,
                lot.location.name if lot.location else "",
            ],
            _item_url(lot.item),
        )
        for lot in queries.expiring_lots(request.user, today)
    ]
    return headers, rows


def overdue(request, today, start, end):
    headers = ["Tag", "Item", "Department", "Borrower", "ID", "Class", "Due", "Days overdue"]
    rows = [
        (
            [
                c.item.tag,
                c.item.name,
                c.item.department.code,
                str(c.person.full_name if c.person else c.location),
                c.person.external_id if c.person else "",
                c.person.class_group if c.person else "",
                c.due_on,
                (today - c.due_on).days,
            ],
            _item_url(c.item),
        )
        for c in queries.overdue_checkouts(request.user, today)
    ]
    return headers, rows


def repairs(request, today, start, end):
    headers = ["Tag", "Item", "Department", "Type", "Status", "Reported", "Days open", "Problem", "Vendor"]
    rows = [
        (
            [
                m.item.tag,
                m.item.name,
                m.item.department.code,
                m.get_kind_display(),
                m.get_status_display(),
                m.reported_at.date(),
                (today - timezone.localtime(m.reported_at).date()).days,
                m.problem,
                m.vendor,
            ],
            _item_url(m.item),
        )
        for m in queries.open_maintenance(request.user)
    ]
    return headers, rows


def not_seen(request, today, start, end):
    headers = ["Tag", "Item", "Department", "Status", "Location", "Last seen"]
    rows = [
        (
            [
                i.tag,
                i.name,
                i.department.code,
                i.get_status_display(),
                i.home_location.name if i.home_location else "",
                timezone.localtime(i.last_seen_at).date() if i.last_seen_at else "never",
            ],
            _item_url(i),
        )
        for i in queries.not_seen(request.user, today)
    ]
    return headers, rows


def warranty(request, today, start, end):
    headers = ["Tag", "Item", "Department", "Serial", "Warranty until", "Days left"]
    rows = [
        (
            [
                i.tag,
                i.name,
                i.department.code,
                i.serial_number,
                i.warranty_until,
                (i.warranty_until - today).days,
            ],
            _item_url(i),
        )
        for i in queries.warranty_expiring(request.user, today)
    ]
    return headers, rows


def service(request, today, start, end):
    headers = ["Tag", "Item", "Department", "Location", "Service due", "Days"]
    rows = [
        (
            [
                i.tag,
                i.name,
                i.department.code,
                i.home_location.name if i.home_location else "",
                i.next_service_due,
                (i.next_service_due - today).days,
            ],
            _item_url(i),
        )
        for i in queries.service_due(request.user, today)
    ]
    return headers, rows


def licences(request, today, start, end):
    headers = ["Tag", "Licence", "Department", "Seats", "In use", "Expires", "Days left"]
    rows = [
        (
            [
                i.tag,
                i.name,
                i.department.code,
                i.seat_count if i.seat_count is not None else "unlimited",
                i.seats_used(),
                i.expires_on,
                (i.expires_on - today).days if i.expires_on else "",
            ],
            _item_url(i),
        )
        for i in queries.licences_expiring(request.user, today)
    ]
    return headers, rows


def keys(request, today, start, end):
    headers = ["Tag", "Key", "Opens", "Held by", "Since", "Due"]
    rows = [
        (
            [
                c.item.tag,
                c.item.name,
                c.item.specs.get("opens", ""),
                str(c.borrower),
                timezone.localtime(c.checked_out_at).date(),
                c.due_on or "",
            ],
            _item_url(c.item),
        )
        for c in queries.key_register(request.user)
    ]
    return headers, rows


def disposals(request, today, start, end):
    headers = ["Tag", "Item", "Department", "Category", "Disposed on", "Method", "Purchase cost", "Note"]
    rows = [
        (
            [
                i.tag,
                i.name,
                i.department.code,
                i.category.name,
                i.disposed_on,
                i.get_disposal_method_display(),
                i.purchase_cost,
                i.disposal_note,
            ],
            _item_url(i),
        )
        for i in queries.disposals(request.user, start, end)
    ]
    return headers, rows


def consumption(request, today, start, end):
    headers = ["Tag", "Item", "Department", "Reason", "Quantity", "Unit"]
    rows = [
        (
            [
                r["item__tag"],
                r["item__name"],
                r["item__department__name"],
                "Used" if r["reason"] == "use" else "Written off",
                -r["total"],
                r["item__unit"],
            ],
            f"/items/{r['item__id']}/",
        )
        for r in queries.consumption(request.user, start, end)
    ]
    return headers, rows


REPORTS = {
    "summary": Report(
        "Department summary", "Items, purchase value and condition per category.", summary, icon="chart-pie"
    ),
    "low-stock": Report("Low stock", "Stock at or below its reorder level.", low_stock, icon="package-minus"),
    "expiring": Report(
        "Expiring stock", "Lots expired or expiring soon (e.g. reagents).", expiring, icon="hourglass"
    ),
    "overdue": Report("Overdue loans", "Loans past their due date.", overdue, icon="clock-alert"),
    "repairs": Report("Open repairs", "Maintenance not yet closed.", repairs, icon="wrench"),
    "not-seen": Report(
        "Not seen recently",
        "Assets nobody has checked for a year — candidates for a search.",
        not_seen,
        icon="scan-line",
    ),
    "warranty": Report("Warranty ending", "Assets whose warranty ends soon.", warranty, icon="shield-check"),
    "service": Report(
        f"{MaintenanceKind.SERVICE.label}s due",
        "Equipment due for servicing in 30 days.",
        service,
        icon="calendar-clock",
    ),
    "licences": Report("Licences expiring", "Software licences expiring soon.", licences, icon="key-round"),
    "keys": Report("Key register", "Keys currently issued.", keys, icon="key"),
    "disposals": Report(
        "Disposals", "Items disposed of or written off.", disposals, dated=True, icon="archive"
    ),
    "consumption": Report(
        "Consumption", "Stock used and written off.", consumption, dated=True, icon="trending-down"
    ),
}


def _date_param(request, name, default):
    try:
        return date.fromisoformat(request.GET.get(name, ""))
    except ValueError:
        return default


@require_GET
def report_index(request):
    return render(request, "reports/index.html", {"reports": REPORTS})


@require_GET
def report_detail(request, slug):
    report = REPORTS.get(slug)
    if report is None:
        raise Http404
    today = timezone.localdate()
    start = _date_param(request, "start", today - timedelta(days=365))
    end = _date_param(request, "end", today)
    headers, rows = report.build(request, today, start, end)
    fmt = request.GET.get("format")
    if fmt in ("csv", "xlsx"):
        return table_response(headers, [cells for cells, _ in rows], slug, fmt)
    return render(
        request,
        "reports/report.html",
        {
            "report": report,
            "reports": REPORTS,
            "slug": slug,
            "headers": headers,
            "rows": rows,
            "start": start,
            "end": end,
        },
    )
