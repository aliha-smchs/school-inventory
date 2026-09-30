from django.urls import path

from core.dataio import views as dataio_views

from . import views

app_name = "inventory"

urlpatterns = [
    path("items/", views.item_list, name="item_list"),
    path("items/export/", dataio_views.export_items, name="item_export"),
    path("items/new/", views.item_create_choose, name="item_create_choose"),
    path("items/new/<str:kind>/", views.item_create, name="item_create"),
    path("items/spec-fields/", views.spec_fields_partial, name="spec_fields"),
    path("items/<int:pk>/", views.item_detail, name="item_detail"),
    path("items/<int:pk>/edit/", views.item_edit, name="item_edit"),
    path("items/<int:pk>/history/", views.item_history, name="item_history"),
    path("items/<int:pk>/dispose/", views.item_dispose, name="item_dispose"),
    path("items/<int:pk>/seen/", views.item_seen, name="item_seen"),
    path("items/<int:pk>/stock/receive/", views.stock_receive, name="stock_receive"),
    path("items/<int:pk>/stock/use/", views.stock_use, name="stock_use"),
    path("items/<int:pk>/lots/<int:lot_pk>/adjust/", views.lot_adjust, name="lot_adjust"),
    path("items/<int:pk>/lots/<int:lot_pk>/write-off/", views.lot_write_off, name="lot_write_off"),
    path("items/<int:pk>/maintenance/new/", views.maintenance_new, name="maintenance_new"),
    path("items/<int:pk>/attachments/new/", views.attachment_new, name="attachment_new"),
    path("maintenance/<int:pk>/", views.maintenance_detail, name="maintenance_detail"),
    path("files/<int:pk>/", views.attachment_download, name="attachment_download"),
    path("files/<int:pk>/delete/", views.attachment_delete, name="attachment_delete"),
    path("labels/", views.labels, name="labels"),
]
