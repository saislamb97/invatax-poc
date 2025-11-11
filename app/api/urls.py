# api/urls.py
from django.urls import path, include
from django.views.decorators.csrf import csrf_exempt
from rest_framework.routers import DefaultRouter

from api.views import (
    # ViewSets
    VoiceViewSet,
    AvatarViewSet,
    AgentViewSet,
    ApiUserViewSet,
    VisitorViewSet,
    ChatViewSet,
    KnowledgeViewSet,
    DocumentViewSet,
    testView,
)

app_name = "api"

router = DefaultRouter()
router.register(r"voices", VoiceViewSet, basename="voice")
router.register(r"avatars", AvatarViewSet, basename="avatar")
router.register(r"agents", AgentViewSet, basename="agent")
router.register(r"api-users", ApiUserViewSet, basename="api-user")
router.register(r"visitors", VisitorViewSet, basename="visitor")
router.register(r"chats", ChatViewSet, basename="chat")
router.register(r"knowledge", KnowledgeViewSet, basename="knowledge")
router.register(r"documents", DocumentViewSet, basename="document")

urlpatterns = [
    path("", include(router.urls)),
    path("test/", testView, name="test"),
]
