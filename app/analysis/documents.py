# analysis/documents.py
from __future__ import annotations

from django.conf import settings
from django_elasticsearch_dsl import Document, Index, fields
from django_elasticsearch_dsl.registries import registry
from .models import History


def _index_cfg():
    name = getattr(settings, "ES_INDEX_ANALYSIS_HISTORY", "analysis_history")
    shards = int(getattr(settings, "ES_SHARDS", 1))
    replicas = int(getattr(settings, "ES_REPLICAS", 0))
    refresh = getattr(settings, "ES_REFRESH_INTERVAL", "1s")
    return name, {"number_of_shards": shards, "number_of_replicas": replicas, "refresh_interval": refresh}


_idx_name, _idx_settings = _index_cfg()
hist_idx = Index(_idx_name)
hist_idx.settings(**_idx_settings)


@registry.register_document
class HistoryDocument(Document):
    # fast tenant filter
    tenant = fields.ObjectField(properties={
        "user_id": fields.IntegerField(),
    })

    # numeric for aggregations/sorts (be sure to coerce to int in preparer)
    session_id = fields.IntegerField()

    # free text (with .raw for exact match/sort)
    question = fields.TextField(fields={"raw": fields.KeywordField(ignore_above=512)})
    answer   = fields.TextField(fields={"raw": fields.KeywordField(ignore_above=2048)})

    # structured
    citations = fields.ObjectField(multi=True)
    meta      = fields.ObjectField()

    created_at = fields.DateField()

    class Index:
        name = hist_idx._name
        settings = hist_idx._settings

    class Django:
        model = History
        queryset_pagination = 500

    # ---------- preparers ----------
    def prepare_tenant(self, instance: History):
        return {"user_id": int(instance.user_id)}

    def prepare_session_id(self, instance: History):
        sid = getattr(instance, "session_id", None)
        return int(sid) if sid is not None else None
    
    def prepare_citations(self, instance: History):
        data = instance.citations or []
        return [c for c in data if isinstance(c, dict)]