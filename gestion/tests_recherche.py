"""Recherche et filtres de l'inventaire sur tous les champs."""
from datetime import timedelta
from decimal import Decimal

from django.test import TestCase
from django.utils import timezone

from comptes.models import Utilisateur
from core.models import Entite, Localisation
from inventaire.models import CategorieEquipement, Equipement, Famille, Fournisseur, Marque, Modele


class RechercheEquipementsTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="Direction Générale", type=Entite.Type.DG)
        cat = CategorieEquipement.objects.create(code="PC", libelle="Ordinateur portable", famille=Famille.POSTE,
                                                 prefixe_inventaire="PC")
        dell = Marque.objects.create(nom="Dell")
        lat = Modele.objects.create(marque=dell, categorie=cat, reference="Latitude 5420")
        salle = Localisation.objects.create(entite=self.dg, libelle="Salle serveur")
        four = Fournisseur.objects.create(nom="Informatique Plus")
        auj = timezone.localdate()
        self.a = Equipement.objects.create(
            categorie=cat, modele=lat, entite=self.dg, localisation=salle, fournisseur=four, numero_serie="5CG123",
            hostname="DG-0058", adresse_mac="AA:BB:CC:00:11:22", etat=Equipement.Etat.USAGE,
            statut=Equipement.Statut.EN_PANNE, fin_garantie=auj - timedelta(days=5), valeur_acquisition=Decimal("150000"),
            date_acquisition=auj - timedelta(days=400), observations="écran fissuré",
            caracteristiques={"CPU": "Intel Core i7-1185G7", "RAM": "16 Go", "Utilisateur (GLPI)": "k.amrani"})
        self.b = Equipement.objects.create(categorie=cat, entite=self.dg, caracteristiques={"CPU": "Intel Core i5"},
                                           fin_garantie=auj + timedelta(days=300), valeur_acquisition=Decimal("80000"))
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)

    def codes(self, requete):
        r = self.client.get("/equipements/?" + requete)
        self.assertEqual(r.status_code, 200)
        return {e.pk for e in r.context["page_obj"]}

    def test_recherche_tous_les_champs(self):
        a, b = self.a.pk, self.b.pk
        for terme in ("latitude", "dell", "salle", "plus", "i7-1185", "16 Go", "k.amrani", "fissuré", "aa:bb:cc",
                      "dg-0058", "5cg", "panne", "usagé", "Direction"):
            self.assertIn(a, self.codes(f"q={terme}"), terme)
        self.assertEqual(self.codes("q=intel"), {a, b})
        self.assertEqual(self.codes("q=intel i7"), {a})        # tous les mots doivent être trouvés
        self.assertEqual(self.codes('q="core i5"'), {b})       # expression exacte

    def test_recherche_par_beneficiaire(self):
        from operations.services import affecter_rapidement
        u = Utilisateur.objects.create_user("s.benali", password="x" * 12, first_name="Samir", last_name="Benali")
        u.entite = self.dg
        u.save()
        self.b.statut = Equipement.Statut.EN_STOCK
        self.b.save()
        affecter_rapidement(self.b, u, self.admin)
        self.assertEqual(self.codes("q=benali"), {self.b.pk})
        self.assertEqual(self.codes("beneficiaire=samir"), {self.b.pk})

    def test_filtres_avances(self):
        a, b = self.a.pk, self.b.pk
        self.assertEqual(self.codes("cpu=i7"), {a})
        self.assertEqual(self.codes("etat=USAGE"), {a})
        self.assertEqual(self.codes(f"marque={self.a.modele.marque_id}"), {a})
        self.assertEqual(self.codes("garantie_etat=expiree"), {a})
        self.assertEqual(self.codes("garantie_etat=valide"), {b})
        self.assertEqual(self.codes("supervision=non"), {a, b})
        self.assertEqual(self.codes("valeur_min=100000"), {a})
        self.assertEqual(self.codes("valeur_max=100 000"), {b})
        acquis = (timezone.localdate() - timedelta(days=500)).isoformat()
        self.assertEqual(self.codes(f"acquis_du={acquis}&mac=aa:bb"), {a})
        r = self.client.get("/equipements/?cpu=i7")
        self.assertEqual(r.context["avances"]["n"], 1)
        self.assertContains(r, "Plus de filtres (1)")
