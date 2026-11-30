from django.urls import path
from . import views

app_name = "help_center"

urlpatterns = [
    path("", views.help_index, name="help_index"),
    path("status/", views.help_status, name="help_status"),
    path("img/<path:img_path>", views.help_img, name="help_img"),
    path("<section>/<slug:slug>/", views.help_page, name="help_page"),
]
