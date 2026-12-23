from django.apps import AppConfig


class ApiConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "api"

    def import_models(self):
        super().import_models()
        from api.models import public_offer_urls  # noqa: F401

    def ready(self):
        import api.signals
