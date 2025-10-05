from django.urls import path
from . import views

app_name = "mcp"

urlpatterns = [
    path("whatsapp/<str:bot_id>/",  views.whatsapp_webhook,  name="whatsapp_webhook"),
    path("messenger/<str:bot_id>/", views.messenger_webhook, name="messenger_webhook"),
    path("instagram/<str:bot_id>/", views.instagram_webhook, name="instagram_webhook"),
    path("telegram/<str:bot_id>/",  views.telegram_webhook,  name="telegram_webhook"),
]
