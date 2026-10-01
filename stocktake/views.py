from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.models import Department, Role
from accounts.scoping import RoleFlags, get_scoped_object
from core.dataio.tabular import table_response
from core.utils import int_param, safe_next
from inventory.models import Kind, Location
from inventory.services import InventoryError

from . import services
from .models import StockTake, StockTakeLine


class StartForm(forms.Form):
    department = forms.ModelChoiceField(queryset=Department.objects.none(), empty_label="Select department")
    title = forms.CharField(max_length=150)
    location = forms.ModelChoiceField(
        queryset=Location.objects.filter(is_active=True),
        required=False,
        empty_label="Whole department",
        help_text="Only count items kept here. Leave empty for the whole department.",
    )
    note = forms.CharField(required=False, widget=forms.Textarea(attrs={"rows": 2}))

    def __init__(self, *args, user, **kwargs):
        super().__init__(*args, **kwargs)
        departments = Department.objects.for_user(user, Role.HEAD).active()
        self.fields["department"].queryset = departments
        if departments.count() == 1:
            self.fields["department"].initial = departments.first()


class CloseForm(forms.Form):
    apply_adjustments = forms.BooleanField(
        required=False, initial=True, label="Update stock quantities to the counted amounts"
    )
    mark_missing = forms.BooleanField(
        required=False, initial=False, label="Mark available assets that were not found as missing"
    )


@require_GET
def stocktake_list(request):
    stocktakes = StockTake.objects.for_user(request.user).select_related(
        "department", "location", "started_by"
    )
    return render(
        request,
        "stocktake/list.html",
        {"stocktakes": stocktakes, "can_start": request.user.has_role_anywhere(Role.HEAD)},
    )


def stocktake_new(request):
    if not request.user.has_role_anywhere(Role.HEAD):
        raise PermissionDenied
    initial = {"title": f"Stock-take {timezone.localdate():%B %Y}"}
    form = StartForm(request.POST or None, user=request.user, initial=initial)
    if request.method == "POST" and form.is_valid():
        try:
            stocktake = services.start_stocktake(by=request.user, **form.cleaned_data)
        except InventoryError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Started with {stocktake.lines.count()} items to check.")
            return redirect(stocktake)
    return render(request, "stocktake/new.html", {"form": form})


def _lines(stocktake, show):
    lines = stocktake.lines.select_related("item", "item__home_location", "found_location", "verified_by")
    if show == "todo":
        lines = lines.filter(verified_at__isnull=True)
    elif show == "done":
        lines = lines.filter(verified_at__isnull=False)
    return lines


@require_GET
def stocktake_detail(request, pk):
    stocktake = get_scoped_object(
        StockTake.objects.select_related("department", "location"), request.user, pk=pk
    )
    show = request.GET.get("show", "todo" if stocktake.is_open else "all")
    lines = _lines(stocktake, show)
    all_lines = list(stocktake.lines.select_related("item"))
    differences = [
        line for line in all_lines if line.is_verified and line.item.kind == Kind.STOCK and line.difference
    ]
    unverified_assets = [line for line in all_lines if not line.is_verified and line.item.kind == Kind.ASSET]

    if request.GET.get("format") in ("csv", "xlsx"):
        headers = [
            "tag",
            "name",
            "kind",
            "expected",
            "counted",
            "difference",
            "verified_at",
            "verified_by",
            "found_in",
            "unexpected",
            "note",
        ]
        rows = [
            [
                line.item.tag,
                line.item.name,
                line.item.kind,
                line.expected_quantity,
                line.counted_quantity,
                line.difference,
                line.verified_at,
                line.verified_by.username if line.verified_by else "",
                line.found_location.name if line.found_location else "",
                line.unexpected,
                line.note,
            ]
            for line in stocktake.lines.select_related("item", "verified_by", "found_location")
        ]
        return table_response(headers, rows, f"stocktake-{stocktake.pk}", request.GET["format"])

    return render(
        request,
        "stocktake/detail.html",
        {
            "stocktake": stocktake,
            "lines": lines,
            "show": show,
            "progress": _progress(stocktake),
            "differences": differences,
            "unverified_assets": unverified_assets,
            "perms": RoleFlags(request.user, stocktake.department_id),
            "close_form": CloseForm(),
            "locations": Location.objects.filter(is_active=True),
        },
    )


def _progress(stocktake):
    total = stocktake.lines.count()
    verified = stocktake.lines.filter(verified_at__isnull=False).count()
    return {"total": total, "verified": verified, "percent": round(100 * verified / total) if total else 100}


def _fresh(line):
    return StockTakeLine.objects.select_related(
        "item", "item__home_location", "found_location", "verified_by", "stocktake"
    ).get(pk=line.pk)


def _row(request, line, error=None):
    line = _fresh(line)
    return render(
        request,
        "stocktake/_line_row.html",
        {
            "line": line,
            "stocktake": line.stocktake,
            "error": error,
            "flash": True,
            "perms": RoleFlags(request.user, line.stocktake.department_id),
            "progress": _progress(line.stocktake),
            "row_progress": True,
        },
    )


def _scan_result(request, line=None, message="", error=None, ask_count=False):
    """Message under the scan box, plus the updated row swapped into the list out-of-band."""
    context = {"message": message, "error": error, "ask_count": ask_count}
    if line is not None:
        line = _fresh(line)
        context.update(
            {
                "line": line,
                "stocktake": line.stocktake,
                "perms": RoleFlags(request.user, line.stocktake.department_id),
                "progress": _progress(line.stocktake),
            }
        )
    return render(request, "stocktake/_scan_result.html", context)


@require_POST
def stocktake_scan(request, pk):
    stocktake = get_scoped_object(StockTake, request.user, Role.STAFF, pk=pk)
    try:
        line = services.find_line_for_code(
            stocktake=stocktake, by=request.user, code=request.POST.get("code", "")
        )
        if line.item.kind != Kind.ASSET:
            return _scan_result(
                request, line, f"{line.item.tag} · {line.item.name}: enter the count", ask_count=True
            )
        location = Location.objects.filter(pk=int_param(request.POST.get("found_location"))).first()
        services.record_count(line=line, by=request.user, found_location=location)
    except InventoryError as error:
        return _scan_result(request, error=str(error))
    note = " (was not on the list)" if line.unexpected else ""
    return _scan_result(request, line, f"✓ {line.item.tag} · {line.item.name} verified{note}")


@require_POST
def line_count(request, pk, line_pk):
    stocktake = get_scoped_object(StockTake, request.user, Role.STAFF, pk=pk)
    line = get_object_or_404(StockTakeLine, stocktake=stocktake, pk=line_pk)
    from_scan_box = request.htmx and request.htmx.target == "scan-result"
    try:
        if request.POST.get("action") == "clear":
            services.clear_count(line=line, by=request.user)
        else:
            location = Location.objects.filter(pk=int_param(request.POST.get("found_location"))).first()
            services.record_count(
                line=line,
                by=request.user,
                counted_quantity=request.POST.get("counted_quantity"),
                found_location=location,
                note=request.POST.get("note", ""),
            )
    except (InventoryError, ArithmeticError) as error:
        message = str(error) if isinstance(error, InventoryError) else "Enter a number."
        if not request.htmx:
            messages.error(request, message)
            return redirect(safe_next(request, stocktake.get_absolute_url()))
        if from_scan_box:
            return _scan_result(request, line, error=message, ask_count=True)
        return _row(request, line, error=message)
    if not request.htmx:
        messages.success(request, f"{line.item.tag} verified.")
        return redirect(safe_next(request, stocktake.get_absolute_url()))
    if from_scan_box:
        return _scan_result(request, line, f"✓ {line.item.tag} counted")
    return _row(request, line)


def stocktake_close(request, pk):
    stocktake = get_scoped_object(StockTake, request.user, Role.HEAD, pk=pk)
    if request.method != "POST":
        return redirect(stocktake)
    form = CloseForm(request.POST)
    form.is_valid()
    try:
        summary = services.close_stocktake(stocktake=stocktake, by=request.user, **form.cleaned_data)
    except InventoryError as error:
        messages.error(request, str(error))
    else:
        messages.success(
            request,
            f"Stock-take closed. {summary['adjusted']} stock quantities adjusted, "
            f"{summary['missing']} assets marked missing.",
        )
    return redirect(stocktake)
