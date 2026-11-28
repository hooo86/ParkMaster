from django.apps import AppConfig


class GestionConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "gestion"
    verbose_name = "Espace ParcMaster"

    def ready(self):
        # Colonnes paramétrables, actions par lot et historique complet sur toutes les listes d'administration
        from .admin_outils import installer
        installer()
