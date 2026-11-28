"""Écrans et imprimantes dans leurs familles ; codes d'inventaire inexploitables (repris de GLPI) remplacés."""
import re
import unicodedata

from django.db import migrations
from django.utils import timezone


def _norm(t):
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower()


def _code_valide(code):
    if not code or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/_.-]*", code):
        return False
    return len(re.sub(r"[^A-Za-z0-9]", "", code)) >= 3


def classer(apps, schema_editor):
    Categorie = apps.get_model("inventaire", "CategorieEquipement")
    Equipement = apps.get_model("inventaire", "Equipement")
    Sequence = apps.get_model("core", "SequenceNumero")
    for c in Categorie.objects.filter(famille="PERIPHERIQUE"):
        n = _norm(c.libelle)
        if re.search(r"ecran|moniteur|monitor", n):
            c.famille, c.prefixe_inventaire = "ECRAN", c.prefixe_inventaire or "ECR"
            c.save(update_fields=["famille", "prefixe_inventaire"])
        elif re.search(r"imprim|laser|jet d.encre|multifonction|traceur|copieur|printer", n):
            c.famille = "IMPRIMANTE"
            c.save(update_fields=["famille"])

    annee = timezone.localdate().year
    for e in Equipement.objects.select_related("categorie").all():
        if _code_valide(e.code_inventaire):
            continue
        prefixe = e.categorie.prefixe_inventaire or "EQ"
        seq, _ = Sequence.objects.get_or_create(prefixe=prefixe, annee=annee)
        while True:
            seq.dernier_numero += 1
            code = f"{prefixe}-{annee}-{seq.dernier_numero:05d}"
            if not Equipement.objects.filter(code_inventaire=code).exists():
                break
        seq.save(update_fields=["dernier_numero"])
        carac = dict(e.caracteristiques or {})
        if e.code_inventaire and "N° inventaire GLPI" not in carac:
            carac["N° inventaire GLPI"] = e.code_inventaire
        Equipement.objects.filter(pk=e.pk).update(code_inventaire=code, caracteristiques=carac)


class Migration(migrations.Migration):
    dependencies = [("inventaire", "0003_familles_ecran_impression"), ("core", "0002_entite_ref_externe_alter_entite_type")]
    operations = [migrations.RunPython(classer, migrations.RunPython.noop)]
