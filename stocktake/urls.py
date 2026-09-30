from django.urls import path

from . import views

app_name = "stocktake"

urlpatterns = [
    path("", views.stocktake_list, name="list"),
    path("new/", views.stocktake_new, name="new"),
    path("<int:pk>/", views.stocktake_detail, name="detail"),
    path("<int:pk>/scan/", views.stocktake_scan, name="scan"),
    path("<int:pk>/lines/<int:line_pk>/", views.line_count, name="line_count"),
    path("<int:pk>/close/", views.stocktake_close, name="close"),
]
