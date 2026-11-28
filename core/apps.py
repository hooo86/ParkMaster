from django.apps import AppConfig


class CoreConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core"
    verbose_name = "Organisation et paramètres"

    def ready(self):
        from . import audit
        audit.connecter()
