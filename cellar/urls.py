from django.urls import path

from . import views

urlpatterns = [
    path("", views.cellar, name="cellar"),
    path("wines/", views.wines, name="wines"),
    path("wines/add/", views.wine_create, name="wine_create"),
    path("wines/import/", views.wine_import, name="wine_import"),
    path("wines/import/image/<str:article>/", views.wine_import_image, name="wine_import_image"),
    path("wines/<int:pk>/edit/", views.wine_edit, name="wine_edit"),
    path("wines/<int:pk>/retire/", views.wine_retire, name="wine_retire"),
    path("wines/<int:pk>/", views.wine_detail, name="wine_detail"),
    path("wines/<int:pk>/consume/", views.consume, name="consume"),
    path("wines/<int:pk>/reviews/add/", views.review_add, name="review_add"),
    path(
        "wines/<int:pk>/reviews/<int:review_pk>/edit/",
        views.review_edit,
        name="review_edit",
    ),
    path("images/<int:pk>/<str:variant>/", views.wine_image, name="wine_image"),
    path("bottles/add/", views.bottle_add, name="bottle_add"),
    path("bottles/<int:pk>/edit/", views.bottle_edit, name="bottle_edit"),
    path("bottles/<int:pk>/remove/", views.bottle_remove, name="bottle_remove"),
    path("timeline/", views.timeline, name="timeline"),
    path("settings/", views.settings_page, name="settings"),
    path("settings/default-location/", views.default_location_save, name="default_location_save"),
    path("settings/locations/<int:pk>/", views.location_edit, name="location_edit"),
    path("settings/locations/<int:pk>/retire/", views.location_retire, name="location_retire"),
    path("settings/store/", views.store_save, name="store_save"),
    path("settings/store/search/", views.store_search, name="store_search"),
    path("settings/tokens/", views.tokens_page, name="tokens"),
    path("settings/tokens/<int:pk>/revoke/", views.token_revoke, name="token_revoke"),
    path("settings/markdown/<str:kind>/", views.markdown_generate, name="markdown_generate"),
]
