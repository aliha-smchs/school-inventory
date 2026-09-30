from django.urls import path

from . import views

app_name = "circulation"

urlpatterns = [
    path("loans/", views.checkout_list, name="checkout_list"),
    path("loans/<int:pk>/return/", views.checkout_return, name="checkout_return"),
    path("items/<int:pk>/checkout/", views.checkout_create, name="checkout_create"),
    path("lend/", views.lend_lookup, name="lend_lookup"),
    path("people/", views.person_list, name="person_list"),
    path("people/new/", views.person_edit, name="person_create"),
    path("people/search/", views.person_search, name="person_search"),
    path("people/<int:pk>/", views.person_detail, name="person_detail"),
    path("people/<int:pk>/edit/", views.person_edit, name="person_edit"),
]
