from django.core.management.base import BaseCommand
from django.utils import timezone
from agent.models import Voice


class Command(BaseCommand):
    help = "Create the first default Voice record if none exist."

    def handle(self, *args, **options):
        if Voice.objects.exists():
            self.stdout.write(self.style.WARNING("Voices already exist. No action taken."))
            return

        default_voice = Voice.objects.create(
            name="English Female (gTTS)",
            service="gtts",
            voice_id="gtts::en@com",
            gender="female",
            created_at=timezone.now(),
        )

        self.stdout.write(
            self.style.SUCCESS(f"Default voice created: {default_voice.name} ({default_voice.voice_id})")
        )
