from django.urls import path

from . import views

app_name = "system_check"

urlpatterns = [
    path("", views.system_check_page, name="system_check_page"),
    path("api/", views.system_check_api, name="system_check_api"),
]
