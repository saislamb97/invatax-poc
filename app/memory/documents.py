from __future__ import annotations
from django.conf import settings
from django_elasticsearch_dsl import Document, Index, fields
from django_elasticsearch_dsl.registries import registry
from .models import Knowledge, Chat


# ---------------------------------------------------------------------
# Elasticsearch config (from settings/env)
# ---------------------------------------------------------------------
def _es_config():
    return {
        "shards": int(getattr(settings, "ES_SHARDS", 1)),
        "replicas": int(getattr(settings, "ES_REPLICAS", 0)),
        "refresh": getattr(settings, "ES_REFRESH_INTERVAL", "1s"),
        "idx_knowledge": getattr(settings, "ES_INDEX_KNOWLEDGE_META", "knowledge_docs"),
        "idx_chat": getattr(settings, "ES_INDEX_CHAT", "chat_history"),
    }


_cfg = _es_config()


# ---------------------------------------------------------------------
# Indices
# ---------------------------------------------------------------------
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


# ---------------------------------------------------------------------
# KnowledgeDocument (retrieved via agent_id)
# ---------------------------------------------------------------------
@registry.register_document
class KnowledgeDocument(Document):
    """Lightweight mirror of Knowledge metadata (no raw content)."""

    agent_id = fields.IntegerField()
    title = fields.TextField()
    mime_type = fields.KeywordField()
    status = fields.KeywordField()
    meta = fields.ObjectField()
    created_at = fields.DateField()

    class Index:
        name = knowledge_idx._name
        settings = knowledge_idx._settings

    class Django:
        model = Knowledge
        queryset_pagination = 500

    def prepare_agent_id(self, instance: Knowledge):
        return instance.agent_id


# ---------------------------------------------------------------------
# ChatDocument (retrieved via visitor_id)
# ---------------------------------------------------------------------
@registry.register_document
class ChatDocument(Document):
    """Chat summary for search/analysis (no full answer)."""

    visitor_id = fields.IntegerField()
    query = fields.TextField()
    answer = fields.TextField()
    citations = fields.ObjectField(multi=True)
    meta = fields.ObjectField()
    created_at = fields.DateField()

    class Index:
        name = chat_idx._name
        settings = chat_idx._settings

    class Django:
        model = Chat
        queryset_pagination = 500

    def prepare_visitor_id(self, instance: Chat):
        return instance.visitor_id

    def prepare_citations(self, instance: Chat):
        data = instance.citations or []
        return [c for c in data if isinstance(c, dict)]
