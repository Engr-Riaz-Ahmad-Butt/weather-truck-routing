from django.urls import path

from routing import views

urlpatterns = [
    path("health/", views.HealthView.as_view(), name="health"),
]
