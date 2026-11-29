from django.urls import path
from django.views.generic import RedirectView

from . import views

urlpatterns = [
    path("", RedirectView.as_view(pattern_name="readings", permanent=False), name="home"),
    path("readings/", views.readings, name="readings"),
    path("reports/", views.reports, name="reports"),
    path("reports/weight/", views.report_weight, name="report_weight"),
    path("reports/consistency/", views.report_consistency, name="report_consistency"),
    path("reports/composition/", views.report_composition, name="report_composition"),
    path("reports/<slug:metric>/", views.report_metric, name="report_metric"),
    path("imports/", views.imports, name="imports"),
    path("imports/preview/", views.import_preview, name="import_preview"),
    path("imports/<int:pk>/purge/", views.purge_import_run, name="purge_import_run"),
    path("tokens/", views.tokens, name="tokens"),
    path("tokens/<int:pk>/revoke/", views.revoke_token, name="revoke_token"),
    path("tokens/<int:pk>/delete/", views.delete_token, name="delete_token"),
]
