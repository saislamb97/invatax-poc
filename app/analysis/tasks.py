from __future__ import annotations

import logging
from celery import shared_task
from .models import History
from .documents import HistoryDocument

log = logging.getLogger(__name__)


# -------------------------------------------------------------------
# Notification helpers (via notify.producers.emit)
# -------------------------------------------------------------------
def _notify_success(user_id: int, history_id: int) -> None:
    try:
        from notify.producers import emit
        emit(
            user_id=user_id,
            event="analysis.history_synced",
            title="Analysis saved",
            data={"history_id": history_id},
            channels=["dashboard"],
        )
    except Exception:
        log.debug("[analysis] success emit failed", exc_info=True)


def _notify_failure(user_id: int, history_id: int, extra: str = "") -> None:
    try:
        from notify.producers import emit
        msg = f"Failed to sync analysis #{history_id}"
        if extra:
            msg = f"{msg}: {extra}"
        emit(
            user_id=user_id,
            event="analysis.history_sync_failed",
            title="Analysis failed",
            body=msg,
            channels=["dashboard", "email"],
            level="error",
        )
    except Exception:
        log.debug("[analysis] failure emit failed", exc_info=True)


# -------------------------------------------------------------------
# History sync task (DB <-> Elasticsearch)
# -------------------------------------------------------------------
@shared_task(bind=True)
def task_sync_history(self, history_id: int, delete: bool = False) -> None:
    try:
        if delete:
            try:
                HistoryDocument().get(id=history_id).delete(ignore=404)
                log.debug("[analysis] Deleted HistoryDocument for id=%s", history_id)
            except Exception:
                log.debug("[analysis] delete failed silently for id=%s", history_id, exc_info=True)
            return

        qs = History.objects.filter(pk=history_id)
        if not qs.exists():
            log.warning("[analysis] No History object found for id=%s", history_id)
            return

        HistoryDocument().update(qs)
        user_id = qs.first().user_id if hasattr(qs.first(), "user_id") else None

        if user_id:
            _notify_success(user_id, history_id)

    except Exception:
        try:
            user_id = History.objects.filter(pk=history_id).values_list("user_id", flat=True).first()
            if user_id:
                _notify_failure(user_id, history_id, "sync failed with exception")
        except Exception:
            log.debug("[analysis] fallback user_id lookup failed", exc_info=True)

        log.exception("[analysis] history sync failed id=%s", history_id)
