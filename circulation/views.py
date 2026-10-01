from itertools import groupby

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.http import require_GET

from accounts.models import Department, Role
from accounts.scoping import get_scoped_object
from core.dataio.tabular import table_response
from core.scan import extract_tag
from core.utils import int_param, safe_next
from inventory.models import Item, Status
from inventory.services import InventoryError

from . import services
from .forms import CheckoutForm, PersonForm, ReturnForm
from .models import Checkout, Person, PersonKind


def _require_staff(user):
    if not user.has_role_anywhere(Role.STAFF):
        raise PermissionDenied


# ---------------------------------------------------------------------------
# Loans
# ---------------------------------------------------------------------------


@require_GET
def checkout_list(request):
    today = timezone.localdate()
    show = request.GET.get("show", "open")
    if show not in ("open", "overdue", "returned", "all"):
        show = "open"
    qs = Checkout.objects.for_user(request.user).select_related(
        "item", "item__department", "person", "location", "checked_out_by"
    )
    if show == "overdue":
        qs = qs.overdue(today)
    elif show == "returned":
        qs = qs.filter(returned_at__isnull=False).order_by("-returned_at")
    elif show != "all":
        qs = qs.open()
    departments = Department.objects.for_user(request.user).active()
    department = int_param(request.GET.get("department"))
    if department:
        qs = qs.filter(item__department_id=department)
    q = request.GET.get("q", "").strip()
    if q:
        for term in q.split():
            qs = qs.filter(
                Q(item__tag__icontains=term)
                | Q(item__name__icontains=term)
                | Q(person__first_name__icontains=term)
                | Q(person__last_name__icontains=term)
                | Q(person__external_id__iexact=term)
                | Q(person__class_group__iexact=term)
                | Q(location__name__icontains=term)
            )
    group = request.GET.get("group") == "class"
    if group:
        qs = qs.order_by("person__class_group", "person__last_name", "due_on")
    elif show in ("open", "overdue"):
        qs = qs.order_by("due_on", "-checked_out_at")

    fmt = request.GET.get("format")
    if fmt in ("csv", "xlsx"):
        headers = [
            "tag",
            "item",
            "department",
            "borrower",
            "borrower_id",
            "class",
            "quantity",
            "lent",
            "due",
            "returned",
            "overdue_days",
        ]
        rows = [
            [
                c.item.tag,
                c.item.name,
                c.item.department.code,
                str(c.person.full_name if c.person else c.location),
                c.person.external_id if c.person else "",
                c.person.class_group if c.person else "",
                c.quantity,
                c.checked_out_at,
                c.due_on,
                c.returned_at,
                (today - c.due_on).days if c.is_overdue(today) else "",
            ]
            for c in qs
        ]
        return table_response(headers, rows, f"loans-{show}", fmt)

    page = Paginator(qs, 100).get_page(request.GET.get("page"))
    groups = None
    if group:
        groups = [
            (key or "No class", list(rows))
            for key, rows in groupby(page, key=lambda c: c.person.class_group if c.person else "")
        ]
    return render(
        request,
        "circulation/checkout_list.html",
        {
            "page": page,
            "groups": groups,
            "show": show,
            "q": q,
            "departments": departments if departments.count() > 1 else None,
            "department": department,
            "today": today,
        },
    )


def checkout_create(request, pk):
    item = get_scoped_object(
        Item.objects.select_related("category", "department"), request.user, Role.STAFF, pk=pk
    )
    if request.method == "GET" and item.is_asset and item.status != Status.AVAILABLE:
        status = item.get_status_display().lower()
        messages.warning(request, f"{item.tag} can't be checked out: it is {status}.")
        return redirect(item)
    initial = {"due_on": services.default_due_date(item)}
    person = None
    if request.GET.get("person"):
        person = Person.objects.active().filter(pk=int_param(request.GET["person"])).first()
        initial.update({"person": person, "borrower_type": "person"})
    form = CheckoutForm(request.POST or None, item=item, initial=initial)
    if request.method == "POST":
        if form.is_valid():
            try:
                checkout = services.checkout_item(item=item, by=request.user, **form.service_kwargs())
            except InventoryError as error:
                form.add_error(None, str(error))
            else:
                messages.success(request, f"{item.tag} lent to {checkout.borrower}.")
                return redirect(safe_next(request, item.get_absolute_url()))
        person = form.cleaned_data.get("person") if hasattr(form, "cleaned_data") else None
    return render(
        request,
        "circulation/checkout_form.html",
        {
            "item": item,
            "form": form,
            "selected_person": person,
            "selected_people": [person] if person else [],
            "next": request.GET.get("next", ""),
        },
    )


def checkout_return(request, pk):
    checkout = get_scoped_object(
        Checkout.objects.select_related("item", "person", "location"), request.user, Role.STAFF, pk=pk
    )
    if not checkout.is_open:
        messages.info(request, "This loan was already returned.")
        return redirect(checkout.item)
    form = ReturnForm(request.POST or None, checkout=checkout)
    if request.method == "POST" and form.is_valid():
        try:
            services.return_checkout(checkout=checkout, by=request.user, **form.service_kwargs())
        except InventoryError as error:
            form.add_error(None, str(error))
        else:
            messages.success(request, f"{checkout.item.tag} returned.")
            return redirect(safe_next(request, checkout.item.get_absolute_url()))
    return render(
        request,
        "circulation/return_form.html",
        {"checkout": checkout, "item": checkout.item, "form": form, "next": request.GET.get("next", "")},
    )


@require_GET
def lend_lookup(request):
    """From a person's page: scan/type a tag, then go to that item's checkout form."""
    _require_staff(request.user)
    person = get_object_or_404(Person.objects.for_user(request.user), pk=int_param(request.GET.get("person")))
    tag = extract_tag(request.GET.get("tag", ""))
    item = Item.objects.for_user(request.user, Role.STAFF).filter(tag__iexact=tag).first()
    if item is None:
        messages.error(request, f"No item '{tag}' that you can lend.")
        return redirect(person)
    url = reverse("circulation:checkout_create", args=[item.pk])
    return redirect(f"{url}?person={person.pk}&next={person.get_absolute_url()}")


# ---------------------------------------------------------------------------
# People
# ---------------------------------------------------------------------------


@require_GET
def person_list(request):
    _require_staff(request.user)
    qs = (
        Person.objects.for_user(request.user)
        .annotate(open_loans=Count("checkouts", filter=Q(checkouts__returned_at__isnull=True)))
        .order_by("last_name", "first_name")
    )
    q = request.GET.get("q", "").strip()
    kind = request.GET.get("kind", "")
    status = request.GET.get("status", "active")
    if q:
        qs = qs.search(q)
    if kind in PersonKind.values:
        qs = qs.filter(kind=kind)
    if status == "active":
        qs = qs.filter(is_active=True)
    elif status == "inactive":
        qs = qs.filter(is_active=False)
    page = Paginator(qs, 50).get_page(request.GET.get("page"))
    return render(
        request,
        "circulation/person_list.html",
        {"page": page, "q": q, "kind": kind, "status": status, "kinds": PersonKind.choices},
    )


@require_GET
def person_detail(request, pk):
    _require_staff(request.user)
    person = get_object_or_404(Person.objects.for_user(request.user), pk=pk)
    loans = (
        Checkout.objects.for_user(request.user)
        .filter(person=person)
        .select_related("item", "item__department")
    )
    return render(
        request,
        "circulation/person_detail.html",
        {
            "person": person,
            "open_loans": loans.open().order_by("due_on"),
            "past_loans": loans.filter(returned_at__isnull=False).order_by("-returned_at")[:25],
            "today": timezone.localdate(),
            "other_open": Checkout.objects.open()
            .filter(person=person)
            .exclude(pk__in=loans.values("pk"))
            .count(),
        },
    )


def person_edit(request, pk=None):
    _require_staff(request.user)
    person = get_object_or_404(Person.objects.for_user(request.user), pk=pk) if pk else None
    form = PersonForm(request.POST or None, instance=person)
    if request.method == "POST" and form.is_valid():
        person = form.save()
        messages.success(request, "Saved.")
        return redirect(person)
    return render(request, "circulation/person_form.html", {"form": form, "person": person})


@require_GET
def person_search(request):
    """HTMX autocomplete for the checkout form. An exact ID match (a card scan) comes first, preselected."""
    _require_staff(request.user)
    q = request.GET.get("q", "").strip()
    people = []
    exact = None
    if q:
        base = Person.objects.for_user(request.user).active()
        exact = base.filter(external_id__iexact=q).first()
        people = list(base.search(q)[:15])
        if exact:
            people = [exact] + [p for p in people if p.pk != exact.pk]
    return render(request, "circulation/_person_results.html", {"people": people, "exact": exact, "q": q})
