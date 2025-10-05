from django.core.management.base import BaseCommand
from django.db import transaction
from agent.models import Agent, AgentAppearance


class Command(BaseCommand):
    help = "Ensure every Agent has an AgentAppearance. Missing ones will be created with defaults."

    def handle(self, *args, **options):
        created_count = 0
        existing_count = 0

        self.stdout.write(self.style.NOTICE("Checking agent appearances..."))

        with transaction.atomic():
            for agent in Agent.objects.all():
                if hasattr(agent, "appearance") and agent.appearance is not None:
                    existing_count += 1
                    continue

                AgentAppearance.objects.create(agent=agent)
                created_count += 1
                self.stdout.write(self.style.SUCCESS(f"✅ Created appearance for agent: {agent.name}"))

        self.stdout.write(self.style.SUCCESS(
            f"Done. {created_count} created, {existing_count} already existed, {created_count + existing_count} total checked."
        ))
