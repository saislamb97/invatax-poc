from django.apps import AppConfig


class NotifyConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'notify'

    def ready(self):
        # import signals if you later add them
        from . import signals  # noqa
        import api.consumers.notify  # noqa
