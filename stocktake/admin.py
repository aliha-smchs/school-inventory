from django.contrib import admin

from .models import StockTake


@admin.register(StockTake)
class StockTakeAdmin(admin.ModelAdmin):
    list_display = ["title", "department", "location", "started_at", "closed_at"]
    list_filter = ["department"]
