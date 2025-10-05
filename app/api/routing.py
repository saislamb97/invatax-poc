# api/routing.py
from django.urls import re_path
from api.consumers.analysis import AnalysisConsumer
from api.consumers.chat import ChatConsumer
from api.consumers.notify import NotificationConsumer

websocket_urlpatterns = [
    re_path(r"^chat/$", ChatConsumer.as_asgi()),
    re_path(r"^analysis/$", AnalysisConsumer.as_asgi()),
    re_path(r"^notify/$", NotificationConsumer.as_asgi()),
]
