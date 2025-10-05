# notify/signals.py
from django.contrib.auth.signals import user_logged_in
from django.dispatch import receiver
from notify.producers import emit

@receiver(user_logged_in)
def on_login(sender, request, user, **kwargs):
    emit(
        user_id=user.id,
        event="user.logged_in",
        title="Signed in",
        body="Welcome back!",
        level="success",
        channels=["dashboard"],  # or ["dashboard","email"]
        data={"deep_link": "/home"},
    )
