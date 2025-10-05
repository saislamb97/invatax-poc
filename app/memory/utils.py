import os
from django.utils.text import slugify
from django.core.signing import TimestampSigner
from django.utils.text import slugify

# --- signed links for Share Chats ---
signer = TimestampSigner(salt="share-chats")
UNSIGN_SAFETY_MAX_AGE = 7 * 24 * 3600  # 7 days safety window

# ===========================
#         Path Utils
# ===========================
def knowledge_upload_path(instance, filename):
    """
    Upload path:
    knowledge/<agent-name>/<agent-bot_id>/<filename>

    - agent.name slugified
    - agent.bot_id (UUID, stringified)
    - original filename (basename only, sanitized)
    """
    agent = getattr(instance, "agent", None)

    # fallbacks if agent is missing
    agent_name = slugify(getattr(agent, "name", "") or "no-agent")
    bot_id = str(getattr(agent, "bot_id", "no-bot"))

    # clean filename (strip any path)
    base = os.path.basename(filename or "file")

    return f"knowledge/{agent_name}/{bot_id}/{base}"