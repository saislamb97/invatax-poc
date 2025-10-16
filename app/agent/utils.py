from django.utils.text import slugify

# ===========================
#         Path Utils
# ===========================
def avatar_upload_path(instance, filename):
    safe_name = slugify(getattr(instance, "name", "") or "avatar")
    ext = (filename.rsplit(".", 1)[-1] or "").lower()
    subfolder = "thumbnail" if ext in {"jpg", "jpeg", "png", "webp"} else "webgl"
    return f"avatar/{safe_name}/{subfolder}/{filename}"

def agent_upload_path(instance, filename):
    safe_name = slugify(getattr(instance, "name", "") or "agent")
    ext = (filename.rsplit(".", 1)[-1] or "").lower()
    subfolder = "thumbnail" if ext in {"jpg", "jpeg", "png", "webp"} else "webgl"
    return f"agent/{safe_name}/{subfolder}/{filename}"

def voice_upload_path(instance, filename):
    safe_name = slugify(getattr(instance, "name", "") or "voice")
    return f"voice/{safe_name}/{filename}"