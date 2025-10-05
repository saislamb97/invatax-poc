from django.core.management.base import BaseCommand
from django.utils import timezone
from django.db import transaction
from core.models import LLMConfig


class Command(BaseCommand):
    help = "Create a default active LLM configuration if none exists."

    def handle(self, *args, **options):
        with transaction.atomic():
            if LLMConfig.objects.filter(is_active=True).exists():
                active = LLMConfig.objects.filter(is_active=True).first()
                self.stdout.write(
                    self.style.WARNING(f"Active LLMConfig already exists: {active}")
                )
                return

            cfg = LLMConfig.objects.create(
                name="default-openai",
                llm_service="openai",
                text_model="gpt-4o",
                embed_model="text-embedding-3-small",
                tts_service="gtts",
                tts_model="gtts",
                stt_service="openai",
                stt_model="whisper-1",
                is_active=True,
                created_at=timezone.now(),
            )

            self.stdout.write(
                self.style.SUCCESS(f"Default LLMConfig created: {cfg}")
            )
