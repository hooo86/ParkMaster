from django.core.management.base import BaseCommand, CommandError

from core.import_entites import ErreurImport, importer


class Command(BaseCommand):
    help = "Importe l'arborescence des entités (DG, DR, unités, antennes) depuis un fichier Excel."

    def add_arguments(self, parser):
        parser.add_argument("fichier", help="Fichier .xlsx (ex. export Odoo « Unité opérationnelle »)")
        parser.add_argument("--simulation", action="store_true", help="Afficher l'arborescence sans rien enregistrer")

    def handle(self, *args, **opts):
        try:
            with open(opts["fichier"], "rb") as f:
                r = importer(f, simulation=opts["simulation"])
        except (OSError, ErreurImport) as e:
            raise CommandError(str(e)) from e
        for n in r["arbre"]:
            self.stdout.write(f"{'    ' * n['niveau']}{n['nom']}  [{n['type']} · {n['code']}]")
        c = r["compte"]
        self.stdout.write(self.style.SUCCESS(
            f"{'SIMULATION — ' if r['simulation'] else ''}{r['total']} entités : {c['crees']} créée(s), "
            f"{c['maj']} mise(s) à jour, {c['inchangees']} inchangée(s)."))
