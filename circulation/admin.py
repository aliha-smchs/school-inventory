from django.contrib import admin
from simple_history.admin import SimpleHistoryAdmin

from .models import Checkout, Person


@admin.register(Person)
class PersonAdmin(SimpleHistoryAdmin):
    list_display = ["last_name", "first_name", "kind", "external_id", "grade", "class_group", "is_active"]
    list_filter = ["kind", "is_active", "grade"]
    search_fields = ["first_name", "last_name", "external_id", "email"]


@admin.register(Checkout)
class CheckoutAdmin(SimpleHistoryAdmin):
    list_display = ["item", "borrower", "checked_out_at", "due_on", "returned_at"]
    list_filter = ["returned_at"]
    search_fields = ["item__tag", "person__last_name", "person__external_id"]
    raw_id_fields = ["item", "person"]

    def has_add_permission(self, request):
        return False  # loans are created in the app so stock and status stay consistent
