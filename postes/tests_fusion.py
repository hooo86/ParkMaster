"""Fusion d'un poste supervisé avec un équipement saisi dans l'inventaire."""
from django.test import TestCase, override_settings

from comptes.models import Utilisateur
from core.models import Entite
from inventaire.models import CategorieEquipement, Equipement, Famille, HistoriqueEquipement
from . import services
from .models import Agent

CLE = "cle-test"


@override_settings(POSTES_CLE_ENROLEMENT=CLE)
class FusionTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        self.drc = Entite.objects.create(code="DRC", nom="DR Centre", type=Entite.Type.DR, parent=self.dg)
        cat = CategorieEquipement.objects.create(code="PC", libelle="Ordinateur de bureau", famille=Famille.POSTE,
                                                 prefixe_inventaire="PC")
        # saisi à la main (ou importé de GLPI) : n° de série erroné, pas de nom d'hôte
        self.e = Equipement.objects.create(categorie=cat, entite=self.drc, numero_serie="SAISIE-1",
                                           caracteristiques={"RAM": "4 Go"})
        self.autre = Equipement.objects.create(categorie=cat, entite=self.drc)
        self.agent, _ = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": "DG-0058", "os": "WINDOWS"})
        Agent.objects.filter(pk=self.agent.pk).update(
            statut=Agent.Statut.ACTIF, entite=self.dg, adresse_ip="192.168.3.19", numero_serie="5CG1234XYZ",
            inventaire={"processeur": "Intel Core i5", "ram_go": 8, "os": "Windows 11 Pro",
                        "reseau": [{"mac": "AA:BB:CC:DD:EE:FF"}], "disques": [{"taille_go": 256}]})
        self.agent.refresh_from_db()
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)

    def test_choix_puis_comparaison_puis_fusion(self):
        r = self.client.get(f"/postes/{self.agent.pk}/fusionner/?q={self.e.code_inventaire}")
        self.assertContains(r, self.e.code_inventaire)
        url = f"/postes/{self.agent.pk}/fusionner/{self.e.pk}/"
        r = self.client.get(url)
        self.assertContains(r, "5CG1234XYZ")
        self.assertContains(r, "4 Go")
        # on garde le n° de série saisi, on prend tout le reste du poste
        r = self.client.post(url, {"choix_numero_serie": "equipement", "choix_hostname": "poste",
                                   "choix_adresse_ip": "poste", "choix_adresse_mac": "poste", "choix_CPU": "poste",
                                   "choix_RAM": "poste", "choix_Disque": "poste", "choix_OS": "poste"})
        self.assertRedirects(r, f"/equipements/{self.e.pk}/", fetch_redirect_response=False)
        self.e.refresh_from_db()
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.equipement, self.e)
        self.assertEqual(self.agent.entite, self.drc)  # le poste rejoint l'entité de l'équipement
        self.assertEqual(self.e.numero_serie, "SAISIE-1")
        self.assertEqual((self.e.hostname, str(self.e.adresse_ip), self.e.adresse_mac),
                         ("DG-0058", "192.168.3.19", "AA:BB:CC:DD:EE:FF"))
        self.assertEqual(self.e.caracteristiques["RAM"], "8 Go")
        h = HistoriqueEquipement.objects.get(equipement=self.e, description__startswith="Fusionné")
        self.assertEqual(h.donnees_avant["RAM"], "4 Go")

    def test_equipement_deja_lie_a_un_autre_poste(self):
        ancien, _ = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": "ANCIEN", "os": "WINDOWS"})
        Agent.objects.filter(pk=ancien.pk).update(equipement=self.e)
        url = f"/postes/{self.agent.pk}/fusionner/{self.e.pk}/"
        self.assertContains(self.client.get(url), "ce lien sera retiré")
        self.client.post(url, {})
        ancien.refresh_from_db()
        self.agent.refresh_from_db()
        self.assertIsNone(ancien.equipement)
        self.assertEqual(self.agent.equipement, self.e)

    def test_depuis_la_fiche_equipement(self):
        r = self.client.get(f"/equipements/{self.autre.pk}/")
        self.assertContains(r, "Fusionner avec un poste supervisé")
        r = self.client.get(f"/equipements/{self.autre.pk}/fusionner-poste/")
        self.assertContains(r, "DG-0058")
        self.assertContains(r, f"/postes/{self.agent.pk}/fusionner/{self.autre.pk}/")
        self.assertContains(self.client.get(f"/admin/postes/agent/{self.agent.pk}/change/"), "Fusionner avec un équipement")

    def test_reserve_aux_equipes_techniques(self):
        u = Utilisateur.objects.create_user("lecteur", password="x" * 12)
        self.client.force_login(u)
        self.client.post(f"/postes/{self.agent.pk}/fusionner/{self.e.pk}/", {})
        self.agent.refresh_from_db()
        self.assertIsNone(self.agent.equipement)

    def test_listes_filtrables_chargees(self):
        self.assertContains(self.client.get(f"/equipements/{self.e.pk}/"), "js/listes.js")
        self.assertContains(self.client.get("/admin/inventaire/equipement/add/"), "js/listes.js")
