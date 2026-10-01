from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import Category, Item, Location, MaintenanceRecord, StockLot


@admin.register(Location)
class LocationAdmin(SimpleHistoryAdmin):
    list_display = ["name", "building", "room_code", "is_active"]
    list_filter = ["is_active", "building"]
    search_fields = ["name", "building", "room_code"]


@admin.register(Category)
class CategoryAdmin(SimpleHistoryAdmin):
    list_display = [
        "name",
        "department",
        "default_kind",
        "loanable",
        "default_loan_days",
        "track_expiry",
        "is_active",
    ]
    list_filter = ["department", "default_kind", "is_active"]
    search_fields = ["name"]


class StockLotInline(admin.TabularInline):
    model = StockLot
    extra = 0
    readonly_fields = ["quantity"]
    can_delete = False


@admin.register(Item)
class ItemAdmin(SimpleHistoryAdmin):
    """For admins fixing data. Day-to-day work (and every status/quantity change) happens in the main app."""

    list_display = ["tag", "name", "department", "category", "kind", "status"]
    list_filter = ["department", "kind", "status", "category"]
    search_fields = ["tag", "name", "serial_number", "mac_address"]
    readonly_fields = ["status", "kind", "created_by", "created_at", "updated_at", "last_seen_at"]
    inlines = [StockLotInline]


@admin.register(MaintenanceRecord)
class MaintenanceAdmin(SimpleHistoryAdmin):
    list_display = ["item", "kind", "status", "reported_at", "completed_on"]
    list_filter = ["status", "kind"]
    search_fields = ["item__tag", "item__name", "problem"]
    raw_id_fields = ["item"]
