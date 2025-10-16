from django.core.management.base import BaseCommand
from django.contrib.auth import get_user_model
from django.db import transaction

User = get_user_model()


class Command(BaseCommand):
    help = "Create a default superuser (admin@invatex.tm8.ai) if not already present."

    def handle(self, *args, **options):
        email = "admin@invatex.tm8.ai"
        password = "Team2025;#$:"

        with transaction.atomic():
            if User.objects.filter(email=email).exists():
                self.stdout.write(self.style.WARNING(f"⚠️ User {email} already exists. Skipping."))
                return

            user = User.objects.create_superuser(
                email=email,
                password=password
            )
            self.stdout.write(self.style.SUCCESS(f"✅ Default superuser created: {user.email}"))
