from django.urls import path

from .dataio import views

app_name = "dataio"

urlpatterns = [
    path("<str:key>/", views.import_upload, name="upload"),
    path("<str:key>/sample/", views.sample_file, name="sample"),
    path("<str:key>/<str:token>/", views.import_preview, name="preview"),
]
