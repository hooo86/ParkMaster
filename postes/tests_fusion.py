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


@override_settings(POSTES_CLE_ENROLEMENT=CLE)
class NetbiosMarqueModeleTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        cat = CategorieEquipement.objects.create(code="PC", libelle="Ordinateur de bureau", famille=Famille.POSTE,
                                                 prefixe_inventaire="PC")
        # fiche importée de GLPI : nom usuel, pas de marque ni de modèle
        self.e = Equipement.objects.create(categorie=cat, entite=self.dg, hostname="MICRO ORDINATEUR",
                                           caracteristiques={"Nom GLPI": "MICRO ORDINATEUR"})
        self.agent, _ = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": "DG-0058", "os": "WINDOWS"})
        self.inv = {"fabricant": "Dell Inc.", "modele": "OptiPlex 7010", "processeur": "Intel Core i5", "ram_go": 8,
                    "os": "Microsoft Windows 11 Professionnel 10.0.26100", "architecture": "64 bits"}
        Agent.objects.filter(pk=self.agent.pk).update(statut=Agent.Statut.ACTIF, entite=self.dg, inventaire=self.inv)
        self.agent.refresh_from_db()
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)

    def test_marque_usuelle(self):
        self.assertEqual(services.marque_usuelle("Dell Inc."), "Dell")
        self.assertEqual(services.marque_usuelle("Hewlett-Packard"), "HP")
        self.assertEqual(services.marque_usuelle("LENOVO"), "Lenovo")
        self.assertEqual(services.marque_usuelle("To be filled by O.E.M."), "")

    def test_fusion_garde_les_deux_noms_et_recupere_marque_modele_os(self):
        url = f"/postes/{self.agent.pk}/fusionner/{self.e.pk}/"
        r = self.client.get(url)
        self.assertContains(r, "Nom NetBIOS")
        self.assertContains(r, "Dell OptiPlex 7010")
        self.assertContains(r, "64 bits")
        self.client.post(url, {"choix_modele": "poste", "choix_OS": "poste", "choix_Architecture": "poste"})
        self.e.refresh_from_db()
        self.assertEqual((self.e.hostname, self.e.nom_netbios), ("MICRO ORDINATEUR", "DG-0058"))
        self.assertEqual(str(self.e.modele), "Dell OptiPlex 7010")
        self.assertEqual(self.e.caracteristiques["Architecture"], "64 bits")
        self.assertIn("Windows 11", self.e.caracteristiques["OS"])
        r = self.client.get(f"/equipements/{self.e.pk}/")
        self.assertContains(r, "DG-0058")
        self.assertContains(r, "MICRO ORDINATEUR")
        self.assertEqual({e.pk for e in self.client.get("/equipements/?q=dg-0058").context["page_obj"]}, {self.e.pk})

    def test_inventaire_remplit_marque_modele_sans_ecraser_le_nom(self):
        from inventaire.models import Marque
        Marque.objects.create(nom="DELL")  # marque existante (import GLPI) : réutilisée, sans doublon
        Agent.objects.filter(pk=self.agent.pk).update(equipement=self.e)
        self.agent.refresh_from_db()
        services.enregistrer_inventaire(self.agent, self.inv)
        self.e.refresh_from_db()
        self.assertEqual(self.e.hostname, "MICRO ORDINATEUR")
        self.assertEqual(self.e.nom_netbios, "DG-0058")
        self.assertEqual((self.e.modele.marque.nom, self.e.modele.reference), ("DELL", "OptiPlex 7010"))
        self.assertEqual(Marque.objects.count(), 1)
        self.assertEqual(self.e.caracteristiques["Architecture"], "64 bits")

    def test_rattachement_automatique_par_nom_netbios(self):
        Equipement.objects.filter(pk=self.e.pk).update(nom_netbios="DG-0058")
        Agent.objects.filter(pk=self.agent.pk).update(inventaire={})
        self.agent.refresh_from_db()
        self.assertEqual(services.rattacher(self.agent), self.e)


@override_settings(POSTES_CLE_ENROLEMENT=CLE)
class ApprobationEtDisquesTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        self.cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.e = Equipement.objects.create(categorie=self.cat, entite=self.dg)
        self.agent, _ = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": "PC-NEUF", "os": "WINDOWS"})
        self.assertEqual(self.agent.statut, Agent.Statut.EN_ATTENTE)
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)

    def test_fusion_approuve_le_poste(self):
        url = f"/postes/{self.agent.pk}/fusionner/{self.e.pk}/"
        self.assertContains(self.client.get(url), "Approuver aussi le poste")
        self.client.post(url, {"approuver": "1"})
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.statut, Agent.Statut.ACTIF)

    def test_bouton_approuver_sur_les_fiches(self):
        self.assertContains(self.client.get(f"/admin/postes/agent/{self.agent.pk}/change/"), "Approuver le poste")
        Agent.objects.filter(pk=self.agent.pk).update(equipement=self.e)
        self.assertContains(self.client.get(f"/equipements/{self.e.pk}/"), "en attente d'approbation")
        r = self.client.post(f"/postes/{self.agent.pk}/approuver/", {"suivant": f"/equipements/{self.e.pk}/"})
        self.assertRedirects(r, f"/equipements/{self.e.pk}/", fetch_redirect_response=False)
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.statut, Agent.Statut.ACTIF)

    def test_approbation_reservee_aux_administrateurs(self):
        from comptes.models import Role, UtilisateurRole
        tech = Utilisateur.objects.create_user("tech", password="x" * 12)
        UtilisateurRole.objects.create(utilisateur=tech, role=Role.TECHNICIEN, entite=self.dg)
        self.client.force_login(tech)
        self.client.post(f"/postes/{self.agent.pk}/approuver/")
        self.agent.refresh_from_db()
        self.assertEqual(self.agent.statut, Agent.Statut.EN_ATTENTE)

    def test_plusieurs_disques_avec_type(self):
        from inventaire.configuration import disques_de, resume_stockage
        Agent.objects.filter(pk=self.agent.pk).update(statut=Agent.Statut.ACTIF, equipement=self.e)
        self.agent.refresh_from_db()
        services.enregistrer_inventaire(self.agent, {"disques": [
            {"modele": "NVMe LITEON", "taille_go": 238, "type": "NVMe"}, {"modele": "ST500", "taille_go": 466, "type": "HDD"}],
            "architecture": "64-bit"})
        self.e.refresh_from_db()
        self.assertEqual(disques_de(self.e.caracteristiques), [{"taille": "238 Go", "type": "NVMe"},
                                                               {"taille": "466 Go", "type": "HDD"}])
        self.assertEqual(resume_stockage(disques_de(self.e.caracteristiques)), "238 Go NVMe + 466 Go HDD")
        self.assertEqual(self.e.caracteristiques["Architecture"], "64 bits")
        self.assertContains(self.client.get(f"/equipements/{self.e.pk}/"), "238 Go NVMe + 466 Go HDD")

    def test_formulaire_disques_et_architecture(self):
        from inventaire.formulaires import EquipementForm
        self.e.caracteristiques = {"Disque": "256 Go + 1 To", "Type de disque": "SSD + HDD", "Architecture": "x64"}
        self.e.save()
        f = EquipementForm(instance=self.e)
        self.assertEqual((f.fields["disque_1_taille"].initial, f.fields["disque_1_type"].initial), ("256 Go", "SSD"))
        self.assertEqual((f.fields["disque_2_taille"].initial, f.fields["disque_2_type"].initial), ("1 To", "HDD"))
        archi = [n for n, c in f.fields.items() if c.label == "Architecture"][0]
        self.assertEqual(f.fields[archi].initial, "64 bits")
        # saisie de trois disques dans l'administration
        r = self.client.get(f"/admin/inventaire/equipement/{self.e.pk}/change/")
        self.assertContains(r, "id_disque_3_taille")
        self.assertContains(r, "js/disques.js")
