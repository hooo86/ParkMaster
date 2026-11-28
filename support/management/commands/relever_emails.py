from django.core.management.base import BaseCommand
from support.email_entrant import relever_boite


class Command(BaseCommand):
    help = "Releve la boite de support (IMAP) et cree / met a jour les tickets."

    def handle(self, *args, **opts):
        self.stdout.write(str(relever_boite()))
