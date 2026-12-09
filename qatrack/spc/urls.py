"""URLs for the SPC app.

The namespace carries the SPC surfaces: series overview (6.0), series chart
(6.1) and the event confirmation dialog (4.5). The weekly review page lands
with task 6.2.
"""

from django.urls import path

from qatrack.spc import views

app_name = "spc"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("mpc/", views.mpc_board, name="mpc-board"),
    path("overview/", views.class_table, name="overview"),
    path("class/<slug:slug>/", views.class_table, name="class-table"),
    path("unit/<int:pk>/", views.unit_board, name="unit-board"),
    path("unit/<int:pk>/leaf-bank/", views.leaf_bank, name="leaf-bank"),
    path("lookup/", views.lookup, name="lookup"),
    path("lookup/<int:pk>/csv/", views.lookup_csv, name="lookup-csv"),
    path("status/", views.status_wall, name="status-wall"),
    path("governance/", views.governance, name="governance"),
    path("tolerances/", views.tolerances, name="tolerances"),
    path("review/", views.weekly_review, name="review"),
    path("review/<slug:class_slug>/", views.weekly_review, name="review-class"),
    path("series/<int:pk>/", views.series_chart, name="series-chart"),
    path(
        "events/<int:pk>/confirm/",
        views.event_confirm,
        name="event-confirm",
    ),
]
