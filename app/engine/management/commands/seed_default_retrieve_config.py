from django.core.management.base import BaseCommand
from django.utils import timezone
from django.db import transaction
from engine.models import RetrieveConfig


class Command(BaseCommand):
    help = "Create a default active RetrieveConfig if none exists."

    def handle(self, *args, **options):
        with transaction.atomic():
            if RetrieveConfig.objects.filter(is_active=True).exists():
                active = RetrieveConfig.objects.filter(is_active=True).first()
                self.stdout.write(
                    self.style.WARNING(f"Active RetrieveConfig already exists: {active}")
                )
                return

            cfg = RetrieveConfig.objects.create(
                name="default-retrieval",
                bm25_candidates=50,
                knn_k=80,
                knn_num_candidates=256,
                hybrid_alpha=0.55,
                rerank_top_k=50,
                final_top_n=12,
                request_timeout=20,
                rerank_model="cross-encoder/ms-marco-MiniLM-L-6-v2",
                rerank_enabled=True,
                structure_use_llm=True,
                structure_max_sections=500,
                structure_windows=[8000, 6000, 4000],
                is_active=True,
                created_at=timezone.now(),
            )

            self.stdout.write(
                self.style.SUCCESS(f"Default RetrieveConfig created: {cfg}")
            )
