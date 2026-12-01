from django.urls import path

from . import views

urlpatterns = [
    path("history/", views.ActivityHistoryView.as_view(), name="audit_history"),
    path("security/", views.SecurityHistoryView.as_view(), name="audit_security"),
]
