"""Affectation rapide, actions par lot, colonnes, tri, historique, groupes (écrans ParcMaster et administration)."""
from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from comptes.models import Role, Utilisateur
from core.models import Entite
from inventaire.models import CategorieEquipement, Equipement, Famille


class AffectationRapideEtLotTests(TestCase):
    def setUp(self):
        from operations.models import Affectation
        self.Affectation = Affectation
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.pc1 = Equipement.objects.create(categorie=cat, entite=self.dg, numero_serie="S1")
        self.pc2 = Equipement.objects.create(categorie=cat, entite=self.dg, numero_serie="S2")
        self.karim = Utilisateur.objects.create_user("k.amrani", password="x" * 12, first_name="Karim", last_name="Amrani",
                                                     entite=self.dg)
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)

    def test_affectation_refusee_hors_entite_puis_transfert(self):
        autre = Entite.objects.create(code="DR-B", nom="DR B", type=Entite.Type.DR, parent=self.dg)
        sous = Entite.objects.create(code="U-A", nom="Unité A", type=Entite.Type.UNITE, parent=self.dg)
        dg2 = Entite.objects.create(code="DG2", nom="Autre racine", type=Entite.Type.DG)
        loin = Utilisateur.objects.create_user("loin", password="x" * 12, entite=dg2)
        r = self.client.post(f"/equipements/{self.pc1.pk}/affecter/", {"beneficiaire": "loin (loin)"}, follow=True)
        self.assertContains(r, "transférez d'abord")
        self.assertFalse(self.Affectation.objects.exists())
        # utilisateur d'une sous-entité : accepté
        proche = Utilisateur.objects.create_user("proche", password="x" * 12, entite=sous)
        self.client.post(f"/equipements/{self.pc2.pk}/affecter/", {"beneficiaire": "proche (proche)"})
        self.assertEqual(self.Affectation.objects.count(), 1)
        # la fiche ne propose que les utilisateurs de l'entité ; le transfert crée un mouvement soumis
        r = self.client.get(f"/equipements/{self.pc1.pk}/")
        self.assertNotIn("loin", [u.username for u in r.context["utilisateurs_actifs"]])
        self.client.post(f"/equipements/{self.pc1.pk}/transferer/", {"destination": autre.pk, "motif": "Test"})
        self.pc1.refresh_from_db()
        m = self.pc1.mouvement_en_cours
        self.assertEqual((m.entite_destination, m.statut), (autre, "DEMANDE"))

    def test_configuration_materielle(self):
        r = self.client.get(f"/admin/inventaire/equipement/{self.pc1.pk}/change/")
        self.assertContains(r, "Configuration matérielle")
        donnees = {k: v for k, v in r.context["adminform"].form.initial.items() if v is not None}
        donnees.update({"categorie": self.pc1.categorie_id, "entite": self.dg.pk, "statut": "EN_STOCK", "etat": "BON",
                        "code_inventaire": self.pc1.code_inventaire, "numero_serie": "S1",
                        "config_0": "Intel Core i5", "config_1": "16 Go", "caracteristiques": '{"Couleur": "noir"}'})
        donnees.pop("created_by", None)
        r = self.client.post(f"/admin/inventaire/equipement/{self.pc1.pk}/change/", donnees)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        self.pc1.refresh_from_db()
        self.assertEqual(self.pc1.caracteristiques, {"CPU": "Intel Core i5", "RAM": "16 Go", "Couleur": "noir"})
        r = self.client.get(f"/equipements/{self.pc1.pk}/")
        self.assertIn(("Processeur", "Intel Core i5"), r.context["config"])
        self.client.post("/equipements/colonnes/", {"colonnes": ["code", "cpu", "ram"]})
        self.assertContains(self.client.get("/equipements/?tri=cpu"), "Intel Core i5")

    def test_affecter_puis_restituer_depuis_la_fiche(self):
        r = self.client.post(f"/equipements/{self.pc1.pk}/affecter/",
                             {"beneficiaire": "Karim Amrani (k.amrani)", "type": "DEFINITIVE"}, follow=True)
        self.assertContains(r, "affecté(s) à")
        self.pc1.refresh_from_db()
        self.assertEqual(self.pc1.statut, "AFFECTE")
        self.assertEqual(self.pc1.affectation_active.statut, "ACTIVE")
        self.client.post(f"/equipements/{self.pc1.pk}/restituer/", {"etat": "BON"})
        self.pc1.refresh_from_db()
        self.assertEqual(self.pc1.statut, "EN_STOCK")
        r = self.client.get(f"/equipements/{self.pc1.pk}/")
        self.assertContains(r, "Historique des affectations")
        self.assertEqual(len(r.context["historique_affectations"]), 1)  # conservée après restitution
        self.assertContains(r, "Karim Amrani")

    def test_actions_par_lot(self):
        ids = [self.pc1.pk, self.pc2.pk]
        self.client.post("/equipements/lot/", {"ids": ids, "action_lot": "affecter",
                                               "valeur_affecter": "Karim Amrani (k.amrani)"})
        self.assertEqual(self.Affectation.objects.count(), 1)  # une seule affectation, une seule décharge
        self.assertEqual(self.Affectation.objects.get().lignes.count(), 2)
        self.client.post("/equipements/lot/", {"ids": ids, "action_lot": "restituer"})
        self.client.post("/equipements/lot/", {"ids": ids, "action_lot": "statut", "valeur_statut": "EN_REPARATION"})
        self.assertEqual(set(Equipement.objects.values_list("statut", flat=True)), {"EN_REPARATION"})
        r = self.client.post("/equipements/lot/", {"ids": [self.pc1.pk], "action_lot": "export"})
        contenu = r.content.decode("utf-8-sig")
        self.assertIn("S1", contenu)
        self.assertNotIn("S2", contenu)

    def test_colonnes_et_tri(self):
        self.client.post("/equipements/colonnes/", {"colonnes": ["code", "serie", "ip"]})
        r = self.client.get("/equipements/?tri=-serie")
        self.assertEqual([c["cle"] for c in r.context["colonnes"]], ["code", "serie", "ip"])
        self.assertEqual([e.numero_serie for e in r.context["page_obj"]], ["S2", "S1"])
        self.client.post("/equipements/colonnes/", {"defaut": "1"})
        self.assertIn("affectation", [c["cle"] for c in self.client.get("/equipements/").context["colonnes"]])


class OutilsAdminTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.pcs = [Equipement.objects.create(categorie=cat, entite=self.dg, numero_serie=f"S{i}") for i in range(3)]
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)

    def test_colonnes_admin(self):
        url = "/admin/inventaire/equipement/"
        self.assertContains(self.client.get(url), "colonnes/")
        self.assertEqual(self.client.get(url + "colonnes/").status_code, 200)
        self.client.post(url + "colonnes/", {"colonnes": ["code_inventaire", "numero_serie", "etat"],
                                             "ordre": "numero_serie,code_inventaire,etat"})
        r = self.client.get(url)
        self.assertEqual(list(r.context["cl"].list_display)[1:], ["numero_serie", "code_inventaire", "etat"])

    def test_modifier_en_lot_export_et_historique(self):
        url = "/admin/inventaire/equipement/"
        ids = [str(p.pk) for p in self.pcs[:2]]
        r = self.client.post(url, {"action": "modifier_en_lot", "_selected_action": ids, "champ": "etat"})
        self.assertContains(r, "Nouvelle valeur")
        self.client.post(url, {"action": "modifier_en_lot", "_selected_action": ids, "champ": "etat", "etat": "HS",
                               "appliquer": "1"})
        self.assertEqual(Equipement.objects.filter(etat="HS").count(), 2)
        r = self.client.post(url, {"action": "exporter_csv", "_selected_action": ids})
        self.assertIn("S0", r.content.decode("utf-8-sig"))
        r = self.client.get(f"{url}{self.pcs[0].pk}/history/")
        self.assertContains(r, "Historique des modifications")
        self.assertContains(r, "HS")  # avant → après issu du journal d'audit
        self.assertEqual(self.client.get("/admin/core/entite/").status_code, 200)

    def test_utilisateurs_filtre_et_action_par_groupe(self):
        from django.contrib.auth.models import Group
        from comptes.groupes import creer_groupes
        creer_groupes()
        u = Utilisateur.objects.create_user("tech1", password="x" * 12)
        techs = Group.objects.get(name="Techniciens")
        self.client.post("/admin/comptes/utilisateur/", {"action": "ajouter_au_groupe", "_selected_action": [u.pk],
                                                         "groupe": techs.pk, "entite": self.dg.pk, "confirmer": "1"})
        self.assertTrue(u.roles.filter(role=Role.TECHNICIEN, entite=self.dg).exists())
        self.assertTrue(u.groups.filter(pk=techs.pk).exists())
        r = self.client.get(f"/admin/comptes/utilisateur/?groups__id__exact={techs.pk}")
        self.assertContains(r, "tech1")
        self.client.post("/admin/comptes/utilisateur/", {"action": "retirer_du_groupe", "_selected_action": [u.pk],
                                                         "groupe": techs.pk, "confirmer": "1"})
        self.assertFalse(u.roles.exists())
        self.assertFalse(u.groups.exists())

    def test_tickets_par_lot(self):
        from support.models import Ticket
        t1 = Ticket.objects.create(titre="A", description="x", entite=self.dg)
        t2 = Ticket.objects.create(titre="B", description="x", entite=self.dg)
        self.assertEqual(self.client.get("/tickets/?vue=liste&tri=titre").status_code, 200)
        self.client.post("/tickets/lot/", {"ids": [t1.pk, t2.pk], "action_lot": "priorite", "valeur_priorite": "HAUTE"})
        self.client.post("/tickets/lot/", {"ids": [t1.pk], "action_lot": "assigner", "valeur_assigner": "admin"})
        t1.refresh_from_db()
        self.assertEqual((t1.priorite, t1.assigne_a), ("HAUTE", self.admin))


class AssistantTransfertTests(TestCase):
    def setUp(self):
        from operations.models import Mouvement
        self.Mouvement = Mouvement
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        self.est = Entite.objects.create(code="DR-EST", nom="DR Est", type=Entite.Type.DR, parent=self.dg)
        self.ouest = Entite.objects.create(code="DR-OUEST", nom="DR Ouest", type=Entite.Type.DR, parent=self.dg)
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.pc = Equipement.objects.create(categorie=cat, entite=self.est, numero_serie="S1")
        self.nadia = Utilisateur.objects.create_user("n.saadi", password="x" * 12, first_name="Nadia", entite=self.ouest)
        self.autre = Utilisateur.objects.create_user("autre", password="x" * 12, entite=self.est)
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)
        self.url = f"/equipements/{self.pc.pk}/transferer/"

    def test_page_assistant(self):
        r = self.client.get(self.url)
        self.assertContains(r, "Prochaine affectation")
        self.assertContains(r, "donnees-utilisateurs")
        self.assertNotIn(self.est, r.context["entites"])  # pas de transfert vers son entité actuelle

    def test_controles(self):
        from datetime import date
        r = self.client.post(self.url, {"date": "2020-01-01", "motif": "x", "destination": self.ouest.pk})
        self.assertContains(r, "passé")
        r = self.client.post(self.url, {"motif": "x", "destination": self.ouest.pk, "beneficiaire": self.autre.pk})
        self.assertContains(r, "appartient pas")
        r = self.client.post(self.url, {"motif": "", "destination": self.ouest.pk})
        self.assertContains(r, "motif")
        self.assertFalse(self.Mouvement.objects.exists())
        self.assertTrue(date.today())

    def test_transfert_puis_affectation_a_la_reception(self):
        from operations import services as sv
        demain = (timezone.localdate() + timedelta(days=1)).isoformat()
        r = self.client.post(self.url, {"date": demain, "motif": "Nouvel agent", "destination": self.ouest.pk,
                                        "beneficiaire": self.nadia.pk, "etat": "USAGE"})
        self.assertRedirects(r, f"/equipements/{self.pc.pk}/", fetch_redirect_response=False)
        m = self.Mouvement.objects.get()
        self.assertEqual((m.entite_destination, m.beneficiaire_prevu, m.statut, str(m.date_prevue), m.motif),
                         (self.ouest, self.nadia, "DEMANDE", demain, "Nouvel agent"))
        self.pc.refresh_from_db()
        self.assertEqual((self.pc.etat, m.lignes.get().etat_depart), ("USAGE", "USAGE"))
        # circuit complet : validation, expédition, réception → affectation automatique à Nadia
        while m.statut == "DEMANDE":
            sv.valider_mouvement(m, self.admin)
            m.refresh_from_db()
        sv.expedier_mouvement(m, self.admin)
        m.refresh_from_db()
        sv.receptionner_mouvement(m, self.admin, {})
        self.pc.refresh_from_db()
        self.assertEqual((self.pc.entite, self.pc.statut), (self.ouest, "AFFECTE"))
        self.assertEqual(self.pc.affectation_active.lignes_beneficiaires.get().utilisateur, self.nadia)
