from django.core.management.base import BaseCommand
from notifications.alertes import executer_toutes


class Command(BaseCommand):
    help = "Envoie les alertes planifiees (prets, mouvements, licences, garanties, abonnements internet, SLA, KB)."

    def handle(self, *args, **opts):
        for nom, n in executer_toutes().items():
            self.stdout.write(f"{nom} : {n} e-mail(s)")
