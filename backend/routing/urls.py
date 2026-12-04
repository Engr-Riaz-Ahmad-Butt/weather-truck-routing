from django.urls import path

from routing import views

urlpatterns = [
    path("health/", views.HealthView.as_view(), name="health"),
    path("scenarios/", views.ScenariosView.as_view(), name="scenarios"),
    path("plan/", views.PlanTripView.as_view(), name="plan-trip"),
]
