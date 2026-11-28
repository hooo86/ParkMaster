from django.apps import AppConfig
from django.db.models.signals import post_migrate


class ComptesConfig(AppConfig):
    default_auto_field = 'django.db.models.BigAutoField'
    name = 'comptes'
    verbose_name = "Comptes et Active Directory"

    def ready(self):
        from . import signaux  # noqa: F401
        from .groupes import creer_groupes
        # Groupes standard créés / mis à jour à chaque « migrate » (donc à chaque déploiement)
        post_migrate.connect(lambda **kw: creer_groupes(), sender=self, dispatch_uid="groupes-standard", weak=False)
