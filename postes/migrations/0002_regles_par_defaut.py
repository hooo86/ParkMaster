from django.db import migrations


def creer(apps, schema_editor):
    from postes.supervision import REGLES_PAR_DEFAUT
    Regle = apps.get_model("postes", "RegleSupervision")
    for r in REGLES_PAR_DEFAUT:
        Regle.objects.get_or_create(nom=r["nom"], defaults={k: v for k, v in r.items() if k != "nom"})


class Migration(migrations.Migration):
    dependencies = [("postes", "0001_initial")]
    operations = [migrations.RunPython(creer, migrations.RunPython.noop)]
