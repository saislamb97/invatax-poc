# agent/signals.py
from django.db import transaction
from django.db.models.signals import post_save
from django.dispatch import receiver

from agent.models import Agent, AgentAppearance
from notify.producers import emit


@receiver(post_save, sender=Agent)
def on_agent_post_save(sender, instance: Agent, created: bool, **kwargs):
    """
    - Ensure an AgentAppearance row exists for every Agent.
    - Emit 'agent.created' notification on create.
    """
    # 1) Ensure appearance exists (idempotent)
    AgentAppearance.objects.get_or_create(agent=instance)

    # 2) Emit notification only when created, and only after commit
    if created:
        transaction.on_commit(
            lambda: emit(
                user_id=instance.user_id,
                event="agent.created",
                title=f"Agent “{instance.name}” created",
                data={"agent_id": instance.id, "deep_link": f"/agents/{instance.id}"},
                channels=["dashboard"],
            )
        )
