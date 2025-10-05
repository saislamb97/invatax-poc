# memory/documents.py
from __future__ import annotations

from django.conf import settings
from django_elasticsearch_dsl import Document, Index, fields
from django_elasticsearch_dsl.registries import registry

from .models import Knowledge, Chat


# ==============================
# ES config resolver (settings/env only, no DB)
# ==============================
def _es_config():
    return {
        "shards": int(getattr(settings, "ES_SHARDS", 1)),
        "replicas": int(getattr(settings, "ES_REPLICAS", 0)),
        "refresh": getattr(settings, "ES_REFRESH_INTERVAL", "1s"),
        "idx_knowledge": getattr(settings, "ES_INDEX_KNOWLEDGE_META", "knowledge_docs"),
        "idx_chat": getattr(settings, "ES_INDEX_CHAT", "chat_history"),
    }


_cfg = _es_config()

# Indices
knowledge_idx = Index(_cfg["idx_knowledge"])
knowledge_idx.settings(
    number_of_shards=_cfg["shards"],
    number_of_replicas=_cfg["replicas"],
    refresh_interval=_cfg["refresh"],
)

chat_idx = Index(_cfg["idx_chat"])
chat_idx.settings(
    number_of_shards=_cfg["shards"],
    number_of_replicas=_cfg["replicas"],
    refresh_interval=_cfg["refresh"],
)


# --------------------------------------------------------------------
# KnowledgeDocument
# --------------------------------------------------------------------
@registry.register_document
class KnowledgeDocument(Document):
    tenant = fields.ObjectField(properties={
        "user_id": fields.IntegerField(),
        "agent_id": fields.IntegerField(),
    })

    bot_id = fields.KeywordField()

    title = fields.TextField(fields={"raw": fields.KeywordField(ignore_above=256)})
    mime_type = fields.KeywordField()
    status = fields.KeywordField()
    meta = fields.ObjectField()
    content = fields.TextField()
    created_at = fields.DateField()

    class Index:
        name = knowledge_idx._name
        settings = knowledge_idx._settings

    class Django:
        model = Knowledge
        queryset_pagination = 500

    # ---- preparers ----
    def prepare_tenant(self, instance: Knowledge):
        return {"user_id": instance.user_id, "agent_id": instance.agent_id or 0}

    def prepare_bot_id(self, instance: Knowledge):
        ag = getattr(instance, "agent", None)
        return str(ag.bot_id) if ag and getattr(ag, "bot_id", None) else None

    def prepare_content(self, instance: Knowledge) -> str:
        return instance.content or ""


# --------------------------------------------------------------------
# ChatDocument
# --------------------------------------------------------------------
@registry.register_document
class ChatDocument(Document):
    """
    Mirrors Chat rows for history search/analytics.
    Ensures `visitor_id` and `bot_id` are keyword fields for fast filters/aggregations.
    """

    tenant = fields.ObjectField(properties={
        "user_id": fields.IntegerField(),
        "agent_id": fields.IntegerField(),
    })

    visitor_id = fields.KeywordField()
    bot_id = fields.KeywordField()

    query = fields.TextField(fields={"raw": fields.KeywordField(ignore_above=512)})
    answer = fields.TextField(fields={"raw": fields.KeywordField(ignore_above=2048)})

    citations = fields.ObjectField(multi=True)
    meta = fields.ObjectField()

    created_at = fields.DateField()

    class Index:
        name = chat_idx._name
        settings = chat_idx._settings

    class Django:
        model = Chat
        queryset_pagination = 500

    # ---- preparers ----
    def prepare_tenant(self, instance: Chat):
        return {"user_id": instance.user_id, "agent_id": instance.agent_id or 0}

    def prepare_bot_id(self, instance: Chat):
        ag = getattr(instance, "agent", None)
        return str(ag.bot_id) if ag and getattr(ag, "bot_id", None) else None

    def prepare_citations(self, instance: Chat):
        data = instance.citations or []
        return [c for c in data if isinstance(c, dict)]
