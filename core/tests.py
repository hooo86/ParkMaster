import io

import openpyxl
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase

from comptes.models import Utilisateur
from .import_entites import ErreurImport, importer
from .models import Entite

ENTETE = ("Code", "Nom", "Parent DG", "Parent DR", "Parent Unité", "DG?", "DR?", "Unité?")
LIGNES = [
    ("2", "Direction Régionale Est", "[0] LNHC", "[2] Direction Régionale Est", "[2] Direction Régionale Est", False, True, False),
    ("40", "Unité Béjaia", "[0] LNHC", "[2] Direction Régionale Est", "[40] Unité Béjaia", False, False, True),
    ("47", "Antenne Setif", "[0] LNHC", "[2] Direction Régionale Est", "[40] Unité Béjaia", False, False, False),
    ("41", "Antenne Constantine", "[0] LNHC", "[2] Direction Régionale Est", "[2] Direction Régionale Est", False, False, False),
    ("0", "LNHC", "[0] LNHC", None, None, True, False, False),
]


def classeur(lignes=LIGNES, entete=ENTETE):
    wb = openpyxl.Workbook()
    wb.active.append(entete)
    for l in lignes:
        wb.active.append(l)
    f = io.BytesIO()
    wb.save(f)
    f.seek(0)
    return f


class ImportEntitesTests(TestCase):
    def test_arborescence(self):
        r = importer(classeur())
        self.assertEqual(r["compte"], {"crees": 5, "maj": 0, "inchangees": 0})
        lnhc = Entite.objects.get(code="LNHC")
        est = Entite.objects.get(code="DR-EST")
        bejaia = Entite.objects.get(code="U-BEJAIA")
        setif = Entite.objects.get(code="A-SETIF")
        cne = Entite.objects.get(code="A-CONSTANTINE")
        self.assertEqual((lnhc.type, lnhc.parent), ("DG", None))
        self.assertEqual((est.type, est.parent), ("DR", lnhc))
        self.assertEqual((bejaia.type, bejaia.parent), ("UNITE", est))
        self.assertEqual((setif.type, setif.parent, setif.ref_externe), ("ANTENNE", bejaia, "47"))
        self.assertEqual(cne.parent, est)  # antenne rattachée directement à la DR
        self.assertTrue(setif.chemin.startswith(lnhc.chemin))
        self.assertEqual([n["nom"] for n in r["arbre"]][:3], ["LNHC", "Direction Régionale Est", "Unité Béjaia"])

    def test_reimport_sans_doublon_et_mise_a_jour(self):
        importer(classeur())
        lignes = list(LIGNES)
        lignes[2] = ("47", "Antenne Sétif", "[0] LNHC", "[2] Direction Régionale Est", "[2] Direction Régionale Est", False, False, False)
        r = importer(classeur(lignes))
        self.assertEqual(r["compte"], {"crees": 0, "maj": 1, "inchangees": 4})
        setif = Entite.objects.get(ref_externe="47")
        self.assertEqual((setif.nom, setif.parent.code), ("Antenne Sétif", "DR-EST"))
        self.assertEqual(Entite.objects.count(), 5)

    def test_dg_existante_reprise_comme_racine(self):
        dg = Entite.objects.create(code="DG", nom="Direction Générale", type=Entite.Type.DG)
        importer(classeur())
        self.assertEqual(Entite.objects.filter(type="DG").count(), 1)
        dg.refresh_from_db()
        self.assertEqual((dg.nom, dg.ref_externe), ("LNHC", "0"))
        self.assertEqual(Entite.objects.get(code="DR-EST").parent, dg)

    def test_simulation(self):
        r = importer(classeur(), simulation=True)
        self.assertEqual(r["compte"]["crees"], 5)
        self.assertFalse(Entite.objects.exists())

    def test_erreurs(self):
        with self.assertRaisesMessage(ErreurImport, "absent du fichier"):
            importer(classeur(LIGNES[:3]))  # sans la DG ni le parent
        with self.assertRaisesMessage(ErreurImport, "Colonnes introuvables"):
            importer(classeur(entete=("Identifiant", "Libellé")))
        with self.assertRaises(ErreurImport):
            importer(io.BytesIO(b"pas un fichier excel"))

    def test_regles_de_rattachement(self):
        dg = Entite.objects.create(code="DG", nom="DG", type="DG")
        with self.assertRaises(ValidationError):
            Entite(code="A1", nom="Antenne", type="ANTENNE", parent=dg).clean()

    def test_ecran_d_import(self):
        admin = Utilisateur.objects.create_superuser("admin", "a@exemple.dz", "x" * 12)
        self.client.force_login(admin)
        url = "/admin/core/entite/importer/"
        self.assertContains(self.client.get("/admin/core/entite/"), url)
        f = SimpleUploadedFile("unites.xlsx", classeur().read())
        r = self.client.post(url, {"action": "apercu", "fichier": f})
        self.assertContains(r, "Importer ces 5 entités")
        self.assertFalse(Entite.objects.exists())
        r = self.client.post(url, {"action": "importer"})  # réutilise le fichier de l'aperçu
        self.assertContains(r, "5 entité(s) créée(s)")
        self.assertEqual(Entite.objects.count(), 5)
