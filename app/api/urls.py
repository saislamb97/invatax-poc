# api/urls.py
from django.urls import path, include
from rest_framework import routers

from .views import (
    DashboardView,
    AgentConnectView,
    get_csrf_token,
    test,
    NotificationViewSet,
)

app_name = "api"

# ---- DRF routers ----
router = routers.DefaultRouter()
router.register(r"notify", NotificationViewSet, basename="notify")

# ---- urlpatterns ----
urlpatterns = [
    # API endpoints (router)
    path("", include(router.urls)),

    # Custom views
    path("agent-connect/", AgentConnectView.as_view(), name="agent-connect"),
    path("csrf-token/", get_csrf_token, name="get-csrf-token"),
    path("dashboard/", DashboardView.as_view(), name="dashboard"),
    path("test/", test, name="test"),
]
