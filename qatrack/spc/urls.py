"""URLs for the SPC app.

The namespace carries the SPC surfaces: series overview (6.0), series chart
(6.1) and the event confirmation dialog (4.5). The weekly review page lands
with task 6.2.
"""

from django.urls import path

from qatrack.spc import views

app_name = "spc"

urlpatterns = [
    path("", views.overview, name="overview"),
    path("review/", views.weekly_review, name="review"),
    path("series/<int:pk>/", views.series_chart, name="series-chart"),
    path(
        "events/<int:pk>/confirm/",
        views.event_confirm,
        name="event-confirm",
    ),
]
