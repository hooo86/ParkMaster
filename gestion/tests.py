from datetime import timedelta

from django.test import TestCase
from django.utils import timezone

from comptes.models import Role, Utilisateur, UtilisateurRole
from core.models import Entite
from inventaire.models import CategorieEquipement, Equipement, Famille
from support.models import Ticket


class EspaceTests(TestCase):
    def setUp(self):
        self.dr = Entite.objects.create(code="DR-A", nom="DR A", type=Entite.Type.DR)
        self.autre = Entite.objects.create(code="DR-B", nom="DR B", type=Entite.Type.DR)
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.pc = Equipement.objects.create(categorie=cat, entite=self.dr, numero_serie="SN-A", valeur_acquisition=1000,
                                            date_acquisition=timezone.localdate(), fin_garantie=timezone.localdate() + timedelta(days=10))
        self.pc_autre = Equipement.objects.create(categorie=cat, entite=self.autre, numero_serie="SN-B")
        t = Ticket.objects.create(titre="Écran noir", description="x", entite=self.dr)
        t.equipements.add(self.pc)
        Ticket.objects.create(titre="Résolu", description="x", entite=self.dr, statut=Ticket.Statut.RESOLU,
                              date_resolution=timezone.now())
        self.tech = Utilisateur.objects.create_user("tech", password="x" * 12)
        UtilisateurRole.objects.create(utilisateur=self.tech, role=Role.TECHNICIEN, entite=self.dr)

    def test_connexion_requise_et_reservee_aux_equipes(self):
        self.assertRedirects(self.client.get("/"), "/connexion/?next=/", fetch_redirect_response=False)
        simple = Utilisateur.objects.create_user("simple", password="x" * 12)
        self.client.force_login(simple)
        self.assertEqual(self.client.get("/").status_code, 403)

    def test_pages(self):
        self.client.force_login(self.tech)
        for url in ["/", "/equipements/", "/equipements/?groupe=service", "/equipements/?garantie=30&q=SN",
                    f"/equipements/{self.pc.pk}/", "/tickets/", "/tickets/?vue=liste", "/connexion/"]:
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200 if url != "/connexion/" else 302, url)

    def test_perimetre(self):
        self.client.force_login(self.tech)
        r = self.client.get("/equipements/")
        self.assertContains(r, self.pc.code_inventaire)
        self.assertNotContains(r, self.pc_autre.code_inventaire)
        self.assertEqual(self.client.get(f"/equipements/{self.pc_autre.pk}/").status_code, 404)

    def test_export_csv(self):
        self.client.force_login(self.tech)
        r = self.client.get("/equipements/?export=csv")
        self.assertEqual(r["Content-Type"], "text/csv; charset=utf-8")
        self.assertIn("SN-A", r.content.decode("utf-8-sig"))

    def test_liens_des_emails_renvoient_vers_l_admin(self):
        self.client.force_login(self.tech)
        t = Ticket.objects.first()
        r = self.client.get(t.get_absolute_url())
        self.assertEqual(r.status_code, 302)
        self.assertIn(f"/admin/support/ticket/{t.pk}/change/", r.url)


class AdminDansLaCoqueTests(TestCase):
    def setUp(self):
        self.dr = Entite.objects.create(code="DR-A", nom="DR A", type=Entite.Type.DR)
        self.autre = Entite.objects.create(code="DR-B", nom="DR B", type=Entite.Type.DR)
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.pc = Equipement.objects.create(categorie=cat, entite=self.dr)
        self.pc_autre = Equipement.objects.create(categorie=cat, entite=self.autre)
        self.tech = Utilisateur.objects.create_user("tech", password="x" * 12)
        UtilisateurRole.objects.create(utilisateur=self.tech, role=Role.TECHNICIEN, entite=self.dr)

    def test_technicien_utilise_l_admin_dans_son_perimetre(self):
        self.client.force_login(self.tech)
        r = self.client.get("/admin/inventaire/equipement/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "pm-sidebar")
        self.assertContains(r, self.pc.code_inventaire)
        self.assertNotContains(r, self.pc_autre.code_inventaire)
        self.assertEqual(self.client.get(f"/admin/inventaire/equipement/{self.pc.pk}/change/").status_code, 200)
        self.assertEqual(self.client.get("/admin/inventaire/equipement/add/").status_code, 200)
        # suppression non accordée au technicien, réglages réservés
        self.assertEqual(self.client.get(f"/admin/inventaire/equipement/{self.pc.pk}/delete/").status_code, 403)
        self.assertEqual(self.client.get("/admin/core/parametre/").status_code, 403)
        self.assertEqual(self.client.get("/admin/core/journalaudit/").status_code, 403)

    def test_fenetre_surgissante_sans_barre_laterale(self):
        admin = Utilisateur.objects.create_superuser("admin", "a@exemple.dz", "x" * 12)
        self.client.force_login(admin)
        r = self.client.get("/admin/inventaire/equipement/?_popup=1&_to_field=id")
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "pm-sidebar")
        for url in ["/admin/", "/admin/postes/agent/", "/admin/support/ticket/add/", "/admin/core/entite/"]:
            self.assertContains(self.client.get(url), "pm-sidebar", msg_prefix=url)

    def test_connexion_admin_renvoie_vers_l_espace(self):
        r = self.client.get("/admin/login/?next=/admin/")
        self.assertRedirects(r, "/connexion/?next=/admin/", fetch_redirect_response=False)


class FiltresInventaireTests(TestCase):
    def setUp(self):
        dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        self.ecran = CategorieEquipement.objects.create(code="ECR", libelle="Écran", famille=Famille.ECRAN, prefixe_inventaire="ECR")
        pc = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        Equipement.objects.create(categorie=self.ecran, entite=dg, statut="AFFECTE", numero_serie="E1",
                                  caracteristiques={"Utilisateur (GLPI)": "Service paie"})
        Equipement.objects.create(categorie=pc, entite=dg, statut="EN_PANNE", numero_serie="P1")
        self.client.force_login(Utilisateur.objects.create_superuser("admin", "a@exemple.dz", "x" * 12))

    def compte(self, query):
        return self.client.get("/equipements/?" + query).context["page_obj"].paginator.count

    def test_valeurs_vides_ignorees(self):
        self.assertEqual(self.compte("categorie=&entite=&statut="), 2)

    def test_famille_categorie_statut(self):
        self.assertEqual(self.compte("categorie=f-ECRAN&entite=&statut="), 1)
        self.assertEqual(self.compte(f"categorie={self.ecran.pk}"), 1)
        self.assertEqual(self.compte("statut=EN_PANNE&categorie="), 1)
        self.assertEqual(self.compte("famille=POSTE"), 1)  # liens du tableau de bord

    def test_contact_glpi_affiche(self):
        r = self.client.get("/equipements/")
        self.assertContains(r, "Service paie")
        self.assertContains(r, "Écran (1)")
