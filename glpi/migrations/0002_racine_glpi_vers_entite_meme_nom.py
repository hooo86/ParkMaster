"""La racine GLPI (« Direction Générale ») avait été rattachée à la racine ParcMaster (LNHC) alors qu'une entité
« Direction Générale » existe : on y déplace ce qui a été importé de GLPI sur la racine."""
import unicodedata

from django.db import migrations


def _norm(t):
    return unicodedata.normalize("NFKD", t or "").encode("ascii", "ignore").decode().lower().strip()


def deplacer(apps, schema_editor):
    Entite = apps.get_model("core", "Entite")
    Lien = apps.get_model("glpi", "LienGlpi")
    ContentType = apps.get_model("contenttypes", "ContentType")
    racine_lien = Lien.objects.filter(itemtype="Entity", glpi_id=0).first()
    if racine_lien is None:
        return
    racine = Entite.objects.filter(pk=racine_lien.object_id).first()
    if racine is None or racine.parent_id is not None:
        return
    homonymes = [e for e in Entite.objects.exclude(pk=racine.pk) if _norm(e.nom) == "direction generale"]
    if len(homonymes) != 1:
        return
    cible = homonymes[0]
    racine_lien.object_id = cible.pk
    racine_lien.save(update_fields=["object_id"])
    for app, modele in [("inventaire", "Equipement"), ("core", "Localisation"), ("comptes", "Utilisateur"),
                        ("inventaire", "Licence")]:
        Modele = apps.get_model(app, modele)
        ct = ContentType.objects.filter(app_label=app, model=modele.lower()).first()
        if ct is None:
            continue
        importes = Lien.objects.filter(content_type=ct).values_list("object_id", flat=True)
        Modele.objects.filter(entite=racine, pk__in=list(importes)).update(entite=cible)


class Migration(migrations.Migration):
    dependencies = [("glpi", "0001_initial"), ("core", "0002_entite_ref_externe_alter_entite_type"),
                    ("inventaire", "0004_classement_ecrans_et_codes"), ("comptes", "0003_utilisateur_compte_ad"),
                    ("contenttypes", "0002_remove_content_type_name")]
    operations = [migrations.RunPython(deplacer, migrations.RunPython.noop)]
