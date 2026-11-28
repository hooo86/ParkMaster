from django.core.management.base import BaseCommand

from postes.supervision import executer


class Command(BaseCommand):
    help = ("Supervision des postes : lance les déploiements planifiés, expire les tâches sans réponse, "
            "alerte sur les postes sans contact et purge les anciens relevés (à lancer toutes les 5 minutes).")

    def handle(self, *args, **opts):
        for nom, n in executer().items():
            self.stdout.write(f"{nom} : {n}")
