from django.core.management.base import BaseCommand, CommandError

from glpi.importeur import OPTIONS_PAR_DEFAUT, executer_import
from glpi.models import ImportGlpi


class Command(BaseCommand):
    help = "Importe les données GLPI (API REST configurée dans « Import GLPI » ou dans .env)."

    def add_arguments(self, parser):
        parser.add_argument("--job", type=int, help="Exécuter un import préparé depuis l'interface")
        parser.add_argument("--simulation", action="store_true", help="Tout lire et compter, sans rien enregistrer")
        parser.add_argument("--correspondance", action="append", default=[], metavar="NOM_GLPI=CODE",
                            help="Entité GLPI à rattacher à une entité ParcMaster, ex. « Unité Hammadi=U-REGHAIA »")
        parser.add_argument("--configuration-seule", action="store_true",
                            help="Ne mettre à jour que la configuration matérielle des ordinateurs déjà importés")
        parser.add_argument("--dump", help="Lire une sauvegarde SQL de GLPI (fichier .sql) au lieu de la source configurée")

    def handle(self, *args, **opts):
        if opts["job"]:
            job = ImportGlpi.objects.filter(pk=opts["job"]).first()
            if job is None:
                raise CommandError("Import introuvable.")
        else:
            options = dict(OPTIONS_PAR_DEFAUT)
            options["correspondances"] = dict(c.split("=", 1) for c in opts["correspondance"] if "=" in c)
            options["configuration_seule"] = opts["configuration_seule"]
            job = ImportGlpi.objects.create(simulation=opts["simulation"], options=options)
        client = None
        if opts.get("dump"):
            from glpi.client_dump import ClientGlpiDump
            client = ClientGlpiDump(opts["dump"])
        job = executer_import(job, client=client)
        self.stdout.write(job.journal)
        if job.statut == ImportGlpi.Statut.ECHEC:
            raise CommandError("Import en échec (voir le journal ci-dessus).")
