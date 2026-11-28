from django.core.management.base import BaseCommand
from comptes.ad import synchroniser, tester_connexion


class Command(BaseCommand):
    help = "Synchronise les utilisateurs et roles depuis Active Directory."

    def add_arguments(self, parser):
        parser.add_argument("--test", action="store_true", help="Teste seulement la connexion")

    def handle(self, *args, **opts):
        if opts["test"]:
            self.stdout.write(tester_connexion()[1])
        else:
            self.stdout.write(str(synchroniser()))
