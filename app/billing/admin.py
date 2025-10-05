# billing/admin.py
from __future__ import annotations

from decimal import Decimal
from django import forms
from django.contrib import admin, messages
from django.utils.html import format_html
from django.utils.timezone import now

from .models import Package, TopUpPrice, Subscription


# --------------------------
# Forms
# --------------------------

class PackageForm(forms.ModelForm):
    class Meta:
        model = Package
        fields = "__all__"
        widgets = {
            "description": forms.Textarea(attrs={"rows": 4}),
            "quotas": forms.Textarea(attrs={"rows": 6}),
            "stripe_price_ids": forms.Textarea(attrs={"rows": 3}),
        }

    def clean(self):
        cleaned = super().clean()

        monthly_price: Decimal = cleaned.get("monthly_price") or Decimal("0.00")
        annual_price = cleaned.get("annual_price")  # may be None (computed via discount)
        annual_discount_rate: Decimal = cleaned.get("annual_discount_rate") or Decimal("0.00")
        stripe_price_ids: dict = cleaned.get("stripe_price_ids") or {}

        # --- Stripe id recommendations/requirements ---
        # Monthly: if monthly price > 0, you should have a monthly price id.
        if monthly_price > 0 and "monthly" not in stripe_price_ids:
            self.add_error(
                "stripe_price_ids",
                "monthly_price is set but stripe_price_ids is missing the 'monthly' key.",
            )

        # Annual:
        # If you explicitly set an annual_price, we expect an explicit annual price id too.
        # If you rely on computed annual (12 * monthly * (1 - discount)),
        # you may omit the annual price id and use coupons instead.
        if annual_price is not None and "annual" not in stripe_price_ids:
            self.add_error(
                "stripe_price_ids",
                "annual_price is set but stripe_price_ids is missing the 'annual' key.",
            )

        return cleaned


# --------------------------
# Inlines
# --------------------------

class TopUpPriceInline(admin.TabularInline):
    model = TopUpPrice
    extra = 0
    fields = ("kind", "amount_gbp", "units", "stripe_price_id")
    ordering = ("kind", "amount_gbp")
    show_change_link = True


# --------------------------
# Admins
# --------------------------

@admin.register(Package)
class PackageAdmin(admin.ModelAdmin):
    form = PackageForm
    inlines = [TopUpPriceInline]

    list_display = (
        "name",
        "key",
        "monthly_price",
        "computed_annual_display",
        "annual_price",            # explicit annual (if any)
        "annual_discount_rate",
        "has_monthly_id",
        "has_annual_id",
    )
    list_filter = ("name", "key")
    search_fields = ("name", "key")
    ordering = ("monthly_price", "name")
    readonly_fields = ("computed_annual_display",)
    fieldsets = (
        ("Identity", {"fields": ("key", "name")}),
        ("Pricing", {
            "fields": (
                "monthly_price",
                "annual_price",
                "annual_discount_rate",
                "computed_annual_display",
                "stripe_price_ids",
            )
        }),
        ("Quotas / Features", {"fields": ("quotas", "description")}),
        ("Periods", {
            "classes": ("collapse",),
            "fields": ("monthly_duration_days", "annual_duration_days"),
        }),
    )

    @admin.display(description="Computed annual")
    def computed_annual_display(self, obj: Package) -> str:
        # Show the effective price the system will use
        val = obj.price_for_cycle(Package.CYCLE_ANNUAL)
        note = "(explicit)" if obj.annual_price is not None else "(computed)"
        return f"£{val:.2f} {note}"

    @admin.display(boolean=True, description="Monthly ID")
    def has_monthly_id(self, obj: Package) -> bool:
        return bool((obj.stripe_price_ids or {}).get("monthly"))

    @admin.display(boolean=True, description="Annual ID")
    def has_annual_id(self, obj: Package) -> bool:
        return bool((obj.stripe_price_ids or {}).get("annual"))


@admin.register(TopUpPrice)
class TopUpPriceAdmin(admin.ModelAdmin):
    list_display = ("package", "kind", "amount_gbp", "units", "stripe_price_id")
    list_filter = ("kind", "package")
    search_fields = ("stripe_price_id", "package__name", "package__key")
    ordering = ("package__name", "kind", "amount_gbp")
    autocomplete_fields = ("package",)


@admin.register(Subscription)
class SubscriptionAdmin(admin.ModelAdmin):
    list_display = (
        "user_display",
        "package",
        "billing_cycle",
        "status",
        "is_current_bool",
        "days_remaining_display",
        "current_period_end",
        "stripe_price_id",        # NEW: which recurring price was used
        "created_at",
    )
    list_filter = ("status", "billing_cycle", "package")
    search_fields = (
        "user__email",
        "user__username",
        "stripe_subscription_id",
        "stripe_customer_id",
        "stripe_price_id",
    )
    ordering = ("-created_at",)
    autocomplete_fields = ("user", "package")
    readonly_fields = (
        "created_at",
        "renewed_at",
        "current_period_start",
        "current_period_end",
        "price_locked",
        "stripe_price_id",        # readonly; captured at creation
    )
    fieldsets = (
        ("Owner & Plan", {"fields": ("user", "package", "billing_cycle")}),
        ("Stripe", {"fields": ("stripe_customer_id", "stripe_subscription_id", "stripe_price_id", "price_locked")}),
        ("Status", {"fields": ("status", "pending_cancellation")}),
        ("Period", {"fields": ("current_period_start", "current_period_end", "created_at", "renewed_at")}),
    )

    actions = (
        "action_mark_cancelled",
        "action_mark_expired",
        "action_recompute_period",
        "action_toggle_cancel_at_period_end",
    )

    # ------ helpers ------

    @admin.display(description="User")
    def user_display(self, obj: Subscription) -> str:
        u = obj.user
        return getattr(u, "email", None) or getattr(u, "username", None) or str(u)

    @admin.display(boolean=True, description="Current")
    def is_current_bool(self, obj: Subscription) -> bool:
        return obj.is_current

    @admin.display(description="Days left")
    def days_remaining_display(self, obj: Subscription) -> str:
        return str(obj.days_remaining) if obj.days_remaining is not None else "—"

    # ------ actions ------

    @admin.action(description="Mark selected subscriptions as Cancelled")
    def action_mark_cancelled(self, request, queryset):
        updated = queryset.update(status=Subscription.STATUS_CANCELLED, pending_cancellation=False)
        self.message_user(request, f"Cancelled {updated} subscription(s).", level=messages.SUCCESS)

    @admin.action(description="Mark selected subscriptions as Expired (end now)")
    def action_mark_expired(self, request, queryset):
        count = 0
        for s in queryset:
            s.status = Subscription.STATUS_EXPIRED
            s.current_period_end = now()
            s.pending_cancellation = False
            s.save(update_fields=["status", "current_period_end", "pending_cancellation", "renewed_at"])
            count += 1
        self.message_user(request, f"Expired {count} subscription(s).", level=messages.SUCCESS)

    @admin.action(description="Recompute period (from package & billing cycle)")
    def action_recompute_period(self, request, queryset):
        count = 0
        for s in queryset.select_related("package"):
            s._compute_period()
            s.save(update_fields=["current_period_start", "current_period_end", "renewed_at"])
            count += 1
        self.message_user(request, f"Recomputed period on {count} subscription(s).", level=messages.SUCCESS)

    @admin.action(description="Toggle 'Cancel at period end'")
    def action_toggle_cancel_at_period_end(self, request, queryset):
        count_on = 0
        count_off = 0
        for s in queryset:
            s.pending_cancellation = not s.pending_cancellation
            s.save(update_fields=["pending_cancellation", "renewed_at"])
            if s.pending_cancellation:
                count_on += 1
            else:
                count_off += 1
        self.message_user(
            request,
            f"Toggled pending_cancellation: ON={count_on}, OFF={count_off}.",
            level=messages.SUCCESS,
        )
