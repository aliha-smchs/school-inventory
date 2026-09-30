import django_filters
from django.db.models import F, Q

from accounts.models import Department

from .models import Category, Condition, Item, Kind, Location, Status


class ItemFilter(django_filters.FilterSet):
    q = django_filters.CharFilter(method="filter_q", label="Search")
    department = django_filters.ModelChoiceFilter(queryset=Department.objects.none(), empty_label="All")
    category = django_filters.ModelChoiceFilter(queryset=Category.objects.none(), empty_label="All")
    kind = django_filters.ChoiceFilter(choices=Kind.choices, empty_label="All")
    status = django_filters.ChoiceFilter(
        choices=[("", "Active (not disposed)"), *Status.choices, ("all", "All, including disposed")],
        method="filter_status",
        empty_label=None,
    )
    home_location = django_filters.ModelChoiceFilter(
        queryset=Location.objects.filter(is_active=True), label="Location", empty_label="Any"
    )
    condition = django_filters.ChoiceFilter(choices=Condition.choices, empty_label="Any")
    flag = django_filters.ChoiceFilter(
        label="Show only",
        choices=[
            ("low_stock", "Low stock"),
            ("unprinted", "Label not printed"),
            ("no_serial", "Assets without serial"),
        ],
        method="filter_flag",
        empty_label="Everything",
    )
    sort = django_filters.OrderingFilter(
        fields=(("tag", "tag"), ("name", "name"), ("category__name", "category"), ("updated_at", "updated")),
        empty_label="Tag",
        label="Sort by",
    )

    class Meta:
        model = Item
        fields = ["q", "department", "category", "kind", "status", "home_location", "condition"]

    def __init__(self, data=None, *args, request=None, **kwargs):
        super().__init__(data, *args, **kwargs)
        user = request.user
        departments = Department.objects.for_user(user).active()
        self.filters["department"].queryset = departments
        self.filters["category"].queryset = (
            Category.objects.for_user(user).active().select_related("department")
        )
        if departments.count() < 2:
            del self.filters["department"]

    @property
    def active_count(self):
        """How many filters (other than the search box) are set, for the collapsed filter panel."""
        return sum(1 for key, value in (self.data or {}).items() if key not in ("q", "page") and value)

    @property
    def qs(self):
        qs = super().qs
        # Disposed items are hidden unless a status is chosen explicitly.
        if not self.is_bound or not self.form.cleaned_data.get("status"):
            qs = qs.exclude(status=Status.DISPOSED)
        return qs

    def filter_q(self, queryset, name, value):
        return queryset.search(value)

    def filter_status(self, queryset, name, value):
        if value == "all":
            return queryset
        return queryset.filter(status=value)

    def filter_flag(self, queryset, name, value):
        if value == "low_stock":
            return queryset.filter(
                kind=Kind.STOCK, reorder_level__isnull=False, on_hand__lte=F("reorder_level")
            )
        if value == "unprinted":
            return queryset.filter(label_printed_at__isnull=True)
        if value == "no_serial":
            return queryset.filter(Q(serial_number="") & Q(kind=Kind.ASSET))
        return queryset
