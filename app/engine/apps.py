from django.apps import AppConfig


class EngineConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'engine'
    def ready(self):
        try:
            from engine.mcp import register_mcp_tools
            register_mcp_tools()
        except Exception:
            pass