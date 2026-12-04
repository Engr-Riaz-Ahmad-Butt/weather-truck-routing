from django.urls import include, path

from routing.spa import SPAView

urlpatterns = [
    path("api/", include("routing.urls")),
    # Catch-all last: any non-API path serves the React shell so client-side
    # routing and hard refreshes both work.
    path("", SPAView.as_view(), name="spa"),
    path("<path:unused>", SPAView.as_view(), name="spa-catchall"),
]
