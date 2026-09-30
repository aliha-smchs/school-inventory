from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as BaseUserAdmin
from simple_history.admin import SimpleHistoryAdmin

from .models import Department, Membership, User


class MembershipInline(admin.TabularInline):
    model = Membership
    extra = 1
    autocomplete_fields = ["department"]


@admin.register(User)
class UserAdmin(BaseUserAdmin):
    inlines = [MembershipInline]
    list_display = ["username", "first_name", "last_name", "email", "is_active", "is_superuser", "depts"]
    list_filter = ["is_active", "is_superuser", "memberships__department"]

    @admin.display(description="Departments")
    def depts(self, obj):
        return ", ".join(f"{m.department.code} ({m.get_role_display()})" for m in obj.memberships.all())

    def get_queryset(self, request):
        return super().get_queryset(request).prefetch_related("memberships__department")


@admin.register(Department)
class DepartmentAdmin(SimpleHistoryAdmin):
    list_display = ["code", "name", "is_active", "next_tag_number"]
    search_fields = ["code", "name"]
    list_filter = ["is_active"]


admin.site.site_header = "School Inventory administration"
admin.site.site_title = "School Inventory admin"
