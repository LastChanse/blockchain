from django.urls import path
from . import views

urlpatterns = [
    path("", views.index, name="portal-index"),
    path("register/", views.register, name="portal-register"),
    path("data/", views.data, name="portal-data"),
]