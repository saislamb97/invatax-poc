from __future__ import annotations

from django.urls import path

from .views import SubscriptionView, CheckoutView, CustomerView, WebhookView

app_name = "billing"

urlpatterns = [
    path("", SubscriptionView, name="subscription"),
    path("checkout/", CheckoutView, name="checkout"),
    path("customer-portal/", CustomerView, name="customer_portal"),
    path("webhook/", WebhookView, name="webhook"),
]
