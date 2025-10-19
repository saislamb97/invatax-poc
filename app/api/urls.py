# api/urls.py
from django.urls import path
from django.views.decorators.csrf import csrf_exempt  # ⬅️ add this
from api.views import (
    AgentView,
    VisitorCreateView,
    VisitorListView,
    VisitorView,
    ExportChatsView,
    testView,
)

app_name = "api"

urlpatterns = [
    path("test/", testView, name="test"),
    path("agents/<uuid:bot_id>/", AgentView.as_view(), name="agent-detail"),

    # POST-only endpoint uses Api-Key auth → exempt CSRF at the URL layer
    path("visitors/create/", csrf_exempt(VisitorCreateView.as_view()), name="visitor-create"),

    # GET endpoints (no CSRF needed)
    path("visitors/", VisitorListView.as_view(), name="visitor-list"),
    path("visitors/<str:thread_id>/", VisitorView.as_view(), name="visitor-detail"),
    path("exports/chats/", ExportChatsView.as_view(), name="export-chats"),
]
