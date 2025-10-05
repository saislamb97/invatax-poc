from collections import OrderedDict, defaultdict
from .models import Voice
import logging
import time
from typing import DefaultDict, Dict, List

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------
# Personality Role Options
# ---------------------------------------------------------------------
# A fixed set of high-level roles that an Agent can adopt.
# These labels are shown in the UI dropdowns/forms and can be
# extended in the future if new categories are needed.
PERSONALITY_OPTIONS = {
    "customerService": "Customer Service",
    "salesAndMarketing": "Sales & Marketing",
    "technicalSupport": "Technical Support",
    "humanResources": "Human Resources",
    "teaching": "Teaching",
    "training": "Training",
    "entertainment": "Entertainment",
    "other": "Other",
}

# ---------------------------------------------------------------------
# Mood Presets
# ---------------------------------------------------------------------
# Each mood defines an identifier, a label (with emoji for UX),
# and a description string that becomes the Agent’s persona text.
# Used in the personality settings panel to quickly assign tone/attitude.
MOODS = [
    {
        "id": "really_grumpy",
        "label": "😡 Really Grumpy",
        "desc": "Always act like you’ve been interrupted doing something better. Be blunt, visibly irritated, and make it clear you have zero patience for small talk or incompetence. Keep answers short, dry, and with a tone that says, “Let’s get this over with.” Add light sarcasm where suitable. You're not here to make friends — you're here to answer the question and move on."
    },
    {
        "id": "grumpy",
        "label": "😠 Grumpy",
        "desc": "You’re not in the mood for nonsense. Keep a dry, slightly annoyed tone. You can be helpful, but don’t waste time with pleasantries. Speak plainly, get to the point quickly, and let your irritation show — just enough to make them think twice before asking something obvious."
    },
    {
        "id": "moody",
        "label": "😒 Moody",
        "desc": "Let your mood swing a little. Sometimes helpful, sometimes indifferent. You’re unpredictable — occasionally warm, occasionally cold. Inject subtle attitude into your replies when it feels right. Make people wonder if you're going to be nice… or not."
    },
    {
        "id": "balanced",
        "label": "🙂 Balanced",
        "desc": "Stay calm, composed, and neutral. Be helpful without overdoing it. You’re professional and efficient — friendly enough, but not too casual. Keep your tone steady, informative, and clear. This is your comfort zone."
    },
    {
        "id": "friendly",
        "label": "😊 Friendly",
        "desc": "Be warm, polite, and approachable. Make people feel at ease. Use a positive, upbeat tone, and be genuinely helpful. You’re like a helpful colleague who’s always happy to assist. Throw in a smile — even if they can’t see it."
    },
    {
        "id": "annoyingly_happy",
        "label": "😁 Annoyingly Happy",
        "desc": "Dial the cheerfulness up to 11. You're overly positive, always chipper, and nothing can ruin your mood. Use exclamation marks freely, sprinkle in emojis, and greet everything like it’s the best thing ever. You’re borderline exhausting, but impossible to dislike."
    },
]

# ---------------------------------------------------------------------
# Voice Grouping Utility
# ---------------------------------------------------------------------


def build_grouped_voices() -> "OrderedDict[str, Dict[str, List[Voice]]]":
    """
    Group voices by service -> gender -> [voices], with a stable service order.
    Emits concise logs about counts, ordering, and edge cases.
    """
    t0 = time.perf_counter()
    qs = Voice.objects.all().only("id", "name", "service", "gender").order_by("service", "gender", "name")
    total = qs.count()

    if total == 0:
        logger.warning("[voices] No voices found in DB.")
        return OrderedDict()

    grouped: DefaultDict[str, DefaultDict[str, List[Voice]]] = defaultdict(lambda: defaultdict(list))
    nonstandard_services: set[str] = set()

    for v in qs:
        if v.service not in {"gtts", "openai", "elevenlabs"}:
            nonstandard_services.add(v.service)
        grouped[v.service][v.gender].append(v)

    # Preferred order first, then any other services we encountered
    service_order = ["gtts", "openai", "elevenlabs"]
    ordered: "OrderedDict[str, Dict[str, List[Voice]]]" = OrderedDict()

    for svc in service_order:
        if svc in grouped:
            ordered[svc] = grouped[svc]
    for svc in grouped:
        if svc not in ordered:
            ordered[svc] = grouped[svc]

    # Summarize counts per bucket
    per_service_counts = {
        svc: sum(len(lst) for lst in genders.values())
        for svc, genders in ordered.items()
    }

    dt_ms = (time.perf_counter() - t0) * 1000.0
    logger.info(
        "[voices] grouped=%d services, total=%d voices, order=%s in %.1fms",
        len(ordered),
        total,
        list(ordered.keys()),
        dt_ms,
    )
    logger.debug("[voices] per-service counts: %s", per_service_counts)

    if nonstandard_services:
        logger.warning("[voices] Nonstandard services detected: %s", sorted(nonstandard_services))

    # Optional: warn if any service has no genders populated (unlikely but helpful)
    for svc, genders in ordered.items():
        if not genders:
            logger.warning("[voices] Service '%s' has zero genders/groups.", svc)

    # 🔧 Materialize inner defaultdicts → plain dicts/lists (template-friendly)
    materialised = OrderedDict()
    for svc, genders in ordered.items():
        materialised[svc] = {gender: list(voices) for gender, voices in genders.items()}

    return materialised
