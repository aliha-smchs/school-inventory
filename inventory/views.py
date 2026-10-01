from django import forms
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db import transaction
from django.http import FileResponse, Http404
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from accounts.models import Department, Role
from accounts.scoping import RoleFlags, get_scoped_object
from core.utils import int_param

from . import services
from .filters import ItemFilter
from .forms import (
    AdjustLotForm,
    AttachmentForm,
    BulkSerialsForm,
    DisposeForm,
    InitialStockForm,
    ItemForm,
    MaintenanceCloseForm,
    MaintenanceForm,
    MaintenanceUpdateForm,
    ReceiveStockForm,
    UseStockForm,
    WriteOffForm,
    spec_fields,
)
from .labels import DEFAULT_PRESET, PRESETS, pages
from .models import Attachment, Category, Item, Kind, MaintenanceRecord, StockLot
from .timeline import item_timeline

ITEM_RELATED = ("department", "category", "home_location")


def filtered_items(request):
    qs = Item.objects.for_user(request.user).select_related(*ITEM_RELATED).with_on_hand()
    return ItemFilter(request.GET, queryset=qs, request=request)


@require_GET
def item_list(request):
    item_filter = filtered_items(request)
    page = Paginator(item_filter.qs, 50).get_page(request.GET.get("page"))
    context = {
        "filter": item_filter,
        "page": page,
        "can_add": request.user.has_role_anywhere(Role.STAFF),
    }
    if request.htmx and request.htmx.target == "item-results":
        return render(request, "inventory/_item_table.html", context)
    return render(request, "inventory/item_list.html", context)


def _get_item(request, pk, min_role=Role.VIEWER):
    return get_scoped_object(Item.objects.select_related(*ITEM_RELATED), request.user, min_role, pk=pk)


@require_GET
def item_detail(request, pk):
    item = _get_item(request, pk)
    context = {
        "item": item,
        "perms": RoleFlags(request.user, item.department_id),
        "lots": item.lots.filter(quantity__gt=0).select_related("location") if item.is_stock else [],
        "open_loans": item.checkouts.filter(returned_at__isnull=True).select_related("person", "location"),
        "past_loans": item.checkouts.filter(returned_at__isnull=False).select_related("person", "location")[
            :10
        ],
        "maintenance": item.maintenance.select_related("reported_by")[:20],
        "attachments": item.attachments.all(),
        "movements": item.movements.select_related("created_by", "lot")[:15] if item.is_stock else [],
        "today": timezone.localdate(),
        "open_stocktake_line": _open_stocktake_line(item),
    }
    return render(request, "inventory/item_detail.html", context)


def _open_stocktake_line(item):
    from stocktake.models import StockTakeLine

    return (
        StockTakeLine.objects.filter(item=item, stocktake__closed_at__isnull=True)
        .select_related("stocktake")
        .first()
    )


@require_GET
def item_history(request, pk):
    item = _get_item(request, pk)
    show_secrets = RoleFlags(request.user, item.department_id).edit
    return render(
        request, "inventory/_timeline.html", {"events": item_timeline(item, show_secrets=show_secrets)}
    )


# ---------------------------------------------------------------------------
# Create / edit
# ---------------------------------------------------------------------------


def item_create_choose(request):
    if not request.user.has_role_anywhere(Role.STAFF):
        raise PermissionDenied
    return render(request, "inventory/item_choose_kind.html", {"kinds": Kind})


def item_create(request, kind):
    if kind not in Kind.values:
        raise Http404
    if not request.user.has_role_anywhere(Role.STAFF):
        raise PermissionDenied
    initial = {}
    copy_pk = int_param(request.GET.get("copy"))
    if copy_pk:
        source = get_scoped_object(Item, request.user, Role.STAFF, pk=copy_pk)
        initial = {
            f.name: getattr(source, f.name + "_id", None) if f.is_relation else getattr(source, f.name)
            for f in Item._meta.concrete_fields
            if f.name in ItemForm.COMMON + ItemForm.BY_KIND[source.kind]
            and f.name not in ("tag", "serial_number", "mac_address")
        }
        initial.update({f"spec__{k}": v for k, v in source.specs.items()})
        kind = source.kind
    data = request.POST if request.method == "POST" else None
    form = ItemForm(data, user=request.user, kind=kind, initial=initial)
    stock_form = InitialStockForm(data) if kind == Kind.STOCK else None
    bulk_form = BulkSerialsForm(data) if kind == Kind.ASSET else None

    if (
        request.method == "POST"
        and form.is_valid()
        and all(f.is_valid() for f in (stock_form, bulk_form) if f)
        and _opening_stock_ok(form, stock_form)
    ):
        try:
            with transaction.atomic():
                serials = bulk_form.serial_list() if bulk_form else []
                if serials:
                    created = _create_bulk(form, serials)
                    messages.success(
                        request, f"Added {len(created)} items: {created[0].tag} – {created[-1].tag}."
                    )
                    return redirect(
                        f"{reverse('inventory:item_list')}?category={created[0].category_id}&sort=-updated"
                    )
                item = form.save()
                quantity = stock_form.cleaned_data.get("quantity") if stock_form else None
                if quantity:
                    services.receive_stock(
                        item=item,
                        by=request.user,
                        quantity=quantity,
                        lot_number=stock_form.cleaned_data["lot_number"],
                        expiry_date=stock_form.cleaned_data["expiry_date"],
                        location=stock_form.cleaned_data["location"] or item.home_location,
                        note="Opening stock",
                    )
        except services.InventoryError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"Added {item.tag}.")
            return redirect(item)
    return render(
        request,
        "inventory/item_form.html",
        {"form": form, "stock_form": stock_form, "bulk_form": bulk_form, "kind": Kind(kind)},
    )


def _opening_stock_ok(form, stock_form):
    """Reagents and other expiry-tracked stock need an expiry date on their first lot."""
    if stock_form is None or not stock_form.cleaned_data.get("quantity"):
        return True
    if form.cleaned_data["category"].track_expiry and not stock_form.cleaned_data.get("expiry_date"):
        stock_form.add_error("expiry_date", "This category tracks expiry dates — enter one.")
        return False
    return True


def _create_bulk(form, serials):
    created = []
    for serial in serials:
        item = form.save(commit=False)
        item.pk = None
        item._state.adding = True
        item.tag = ""
        item.serial_number = serial
        item.mac_address = ""  # each device has its own; add them one by one afterwards
        item.save()
        created.append(item)
    return created


def item_edit(request, pk):
    item = _get_item(request, pk, Role.STAFF)
    if item.is_disposed:
        messages.error(request, "Disposed items can't be edited.")
        return redirect(item)
    form = ItemForm(request.POST or None, instance=item, user=request.user)
    if request.method == "POST" and form.is_valid():
        form.save()
        messages.success(request, "Saved.")
        return redirect(item)
    return render(request, "inventory/item_form.html", {"form": form, "item": item, "kind": Kind(item.kind)})


@require_GET
def spec_fields_partial(request):
    """HTMX: re-render the custom fields when the category changes on the item form."""
    category_pk = int_param(request.GET.get("category"))
    category = Category.objects.for_user(request.user).filter(pk=category_pk).first()
    form = forms.Form()
    form.fields.update(spec_fields(category))
    return render(request, "inventory/_spec_fields.html", {"fields": list(form)})


# ---------------------------------------------------------------------------
# Actions
# ---------------------------------------------------------------------------


def _action(request, item, form, template, perform, success, extra=None):
    """Shared GET-form / POST-perform / redirect flow for item actions."""
    if request.method == "POST" and form.is_valid():
        try:
            perform(form.cleaned_data)
        except services.InventoryError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, success)
            return redirect(item)
    return render(request, template, {"item": item, "form": form, **(extra or {})})


def stock_receive(request, pk):
    item = _get_item(request, pk, Role.STAFF)
    form = ReceiveStockForm(request.POST or None, item=item)
    return _action(
        request,
        item,
        form,
        "inventory/action_form.html",
        lambda d: services.receive_stock(item=item, by=request.user, **d),
        "Stock received.",
        {"title": "Receive stock", "button": "Add to stock"},
    )


def stock_use(request, pk):
    item = _get_item(request, pk, Role.STAFF)
    form = UseStockForm(request.POST or None, item=item)
    return _action(
        request,
        item,
        form,
        "inventory/action_form.html",
        lambda d: services.consume_stock(item=item, by=request.user, **d),
        "Usage recorded.",
        {"title": "Record usage", "button": "Take from stock"},
    )


def lot_adjust(request, pk, lot_pk):
    item = _get_item(request, pk, Role.STAFF)
    lot = _get_lot(item, lot_pk)
    form = AdjustLotForm(request.POST or None, initial={"new_quantity": lot.quantity})
    return _action(
        request,
        item,
        form,
        "inventory/action_form.html",
        lambda d: services.adjust_lot(lot=lot, by=request.user, **d),
        "Quantity adjusted.",
        {"title": f"Adjust count — {lot}", "button": "Save count"},
    )


def lot_write_off(request, pk, lot_pk):
    item = _get_item(request, pk, Role.HEAD)
    lot = _get_lot(item, lot_pk)
    form = WriteOffForm(request.POST or None)
    return _action(
        request,
        item,
        form,
        "inventory/action_form.html",
        lambda d: services.write_off_lot(lot=lot, by=request.user, **d),
        "Written off.",
        {"title": f"Write off — {lot}", "button": "Write off", "danger": True},
    )


def _get_lot(item, lot_pk):
    lot = StockLot.objects.filter(item=item, pk=lot_pk).first()
    if lot is None:
        raise Http404
    return lot


def item_dispose(request, pk):
    item = _get_item(request, pk, Role.HEAD)
    form = DisposeForm(request.POST or None)
    return _action(
        request,
        item,
        form,
        "inventory/action_form.html",
        lambda d: services.dispose_item(
            item=item, by=request.user, method=d["method"], disposed_on=d["disposed_on"], note=d["note"]
        ),
        f"{item.tag} disposed.",
        {
            "title": "Dispose / write off item",
            "button": "Dispose",
            "danger": True,
            "intro": "The item stays in the records (with its history) but is removed from active lists.",
        },
    )


@require_POST
def item_seen(request, pk):
    item = _get_item(request, pk, Role.STAFF)
    services.mark_seen(item=item, by=request.user)
    messages.success(request, f"{item.tag} marked as seen today.")
    return redirect(item)


# ---------------------------------------------------------------------------
# Maintenance
# ---------------------------------------------------------------------------


def maintenance_new(request, pk):
    item = _get_item(request, pk, Role.STAFF)
    form = MaintenanceForm(request.POST or None, item=item)
    return _action(
        request,
        item,
        form,
        "inventory/action_form.html",
        lambda d: services.open_maintenance(item=item, by=request.user, **d),
        "Logged.",
        {"title": "Report a problem / log maintenance", "button": "Save"},
    )


def maintenance_detail(request, pk):
    record = get_scoped_object(MaintenanceRecord.objects.select_related("item"), request.user, pk=pk)
    item = record.item
    perms = RoleFlags(request.user, item.department_id)
    update_form = MaintenanceUpdateForm(
        initial={"status": record.status, "vendor": record.vendor, "cost": record.cost}
    )
    close_form = MaintenanceCloseForm(initial={"cost": record.cost})
    if request.method == "POST":
        if not perms.edit:
            raise PermissionDenied
        action = request.POST.get("action")
        form = (
            MaintenanceCloseForm(request.POST) if action == "close" else MaintenanceUpdateForm(request.POST)
        )
        if form.is_valid():
            try:
                if action == "close":
                    services.close_maintenance(record=record, by=request.user, **form.cleaned_data)
                    messages.success(request, "Maintenance closed.")
                else:
                    services.update_maintenance(record=record, by=request.user, **form.cleaned_data)
                    messages.success(request, "Updated.")
                return redirect(item)
            except services.InventoryError as error:
                form.add_error(None, str(error))
        if action == "close":
            close_form = form
        else:
            update_form = form
    return render(
        request,
        "inventory/maintenance_detail.html",
        {
            "record": record,
            "item": item,
            "perms": perms,
            "update_form": update_form,
            "close_form": close_form,
        },
    )


# ---------------------------------------------------------------------------
# Attachments
# ---------------------------------------------------------------------------


def attachment_new(request, pk):
    item = _get_item(request, pk, Role.STAFF)
    form = AttachmentForm(request.POST or None, request.FILES or None)
    if request.method == "POST" and form.is_valid():
        attachment = form.save(commit=False)
        attachment.item = item
        attachment.uploaded_by = request.user
        attachment.save()
        messages.success(request, "File attached.")
        return redirect(item)
    return render(
        request,
        "inventory/action_form.html",
        {"item": item, "form": form, "title": "Attach a file", "button": "Upload", "multipart": True},
    )


@require_GET
def attachment_download(request, pk):
    attachment = get_scoped_object(Attachment, request.user, pk=pk)
    try:
        handle = attachment.file.open("rb")
    except FileNotFoundError:
        raise Http404("File is missing from the server.") from None
    inline = attachment.filename.lower().endswith((".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp"))
    return FileResponse(handle, as_attachment=not inline, filename=attachment.filename)


@require_POST
def attachment_delete(request, pk):
    attachment = get_scoped_object(Attachment, request.user, Role.STAFF, pk=pk)
    item = attachment.item
    attachment.file.delete(save=False)
    attachment.delete()
    messages.success(request, "Attachment removed.")
    return redirect(item)


# ---------------------------------------------------------------------------
# Labels
# ---------------------------------------------------------------------------


def labels(request):
    """Printable label sheet for the items matching the current list filter (or ?ids=1,2,3)."""
    ids = [i for i in request.GET.get("ids", "").split(",") if i.isdigit()]
    if ids:
        items = Item.objects.for_user(request.user).filter(pk__in=ids).select_related(*ITEM_RELATED)
    else:
        items = filtered_items(request).qs
    items = list(items.order_by("tag")[:1000])
    preset = PRESETS.get(request.GET.get("preset", ""), PRESETS[DEFAULT_PRESET])
    try:
        skip = max(0, min(int(request.GET.get("skip", 0)), preset.per_page - 1))
    except ValueError:
        skip = 0
    if request.method == "POST":
        printable = [i.pk for i in items if request.user.has_role(i.department_id, Role.STAFF)]
        Item.objects.filter(pk__in=printable).update(label_printed_at=timezone.now())
        messages.success(request, f"Marked {len(printable)} labels as printed.")
        return redirect(request.get_full_path())
    return render(
        request,
        "labels/sheet.html",
        {
            "pages": pages(items, preset, skip),
            "preset": preset,
            "presets": PRESETS.values(),
            "skip": skip,
            "count": len(items),
            "departments": Department.objects.for_user(request.user),
        },
    )
