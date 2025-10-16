from django.urls import path
from .views import AgentView, ApiUserView, VisitorView, testView

app_name = "api"

urlpatterns = [
    path("test/", testView, name="test"),

    # Agent detail (GET)
    path("agent/<uuid:bot_id>/", AgentView.as_view(), name="agent-detail"),

    # Create/Get ApiUser (POST body: external_user_id + bot_id)
    path("user/", ApiUserView.as_view(), name="apiuser-create-or-get"),

    # Visitor detail (GET by thread_id)
    path("visitor/<str:thread_id>/", VisitorView.as_view(), name="visitor-detail"),
]
