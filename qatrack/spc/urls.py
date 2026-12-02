"""URLs for the SPC app.

The namespace carries deep links for the SPC surfaces (confirm dialog now;
weekly review page and series charts land with the reporting phase).
"""

from django.urls import path

from qatrack.spc import views

app_name = "spc"

urlpatterns = [
    path(
        "events/<int:pk>/confirm/",
        views.event_confirm,
        name="event-confirm",
    ),
]
