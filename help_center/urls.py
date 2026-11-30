from django.urls import path
from . import views

app_name = "help_center"

urlpatterns = [
    path("", views.help_index, name="help_index"),
    # help_status, help_img and help_page are added in Tasks 3 and 4.
]
