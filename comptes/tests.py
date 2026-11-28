from types import SimpleNamespace
from unittest import mock

from django.contrib.auth import authenticate
from django.test import TestCase, override_settings

from core.models import Entite, Parametre
from inventaire.models import CategorieEquipement, Equipement, Famille, HistoriqueEquipement
from operations.models import Affectation, AffectationBeneficiaire, AffectationEquipement
from . import ad
from .models import Utilisateur


class Entree:
    """Entrée LDAP simulée (même accès que ldap3 : entree["attr"].value)."""
    def __init__(self, **attrs):
        self.attrs = attrs

    def __getitem__(self, cle):
        if cle not in self.attrs:
            raise KeyError(cle)
        return SimpleNamespace(value=self.attrs[cle])


def entree(login, dn, **autres):
    return Entree(sAMAccountName=login, distinguishedName=dn, givenName="Karim", sn="Amrani",
                  userAccountControl=512, mail=f"{login}@lnhc.dz", **autres)


class SuppressionUtilisateurTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type="DG")
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.pc = Equipement.objects.create(categorie=cat, entite=self.dg, statut="AFFECTE")
        self.ecran = Equipement.objects.create(categorie=cat, entite=self.dg, statut="AFFECTE")
        self.u = Utilisateur.objects.create_user("partant", password="x" * 12)
        self.collegue = Utilisateur.objects.create_user("collegue", password="x" * 12)
        self.aff = self.affecter(self.pc, [self.u])
        self.partagee = self.affecter(self.ecran, [self.u, self.collegue])

    def affecter(self, eq, personnes):
        a = Affectation.objects.create(entite=self.dg, statut=Affectation.Statut.ACTIVE)
        for i, p in enumerate(personnes):
            AffectationBeneficiaire.objects.create(affectation=a, utilisateur=p, principal=i == 0)
        AffectationEquipement.objects.create(affectation=a, equipement=eq, actif=True)
        return a

    def test_suppression_garde_le_materiel(self):
        self.u.delete()
        # affectation clôturée mais conservée dans l'historique, avec le nom de la personne
        self.aff.refresh_from_db()
        self.assertEqual(self.aff.statut, "RESTITUEE")
        ligne = self.aff.lignes_beneficiaires.get()
        self.assertEqual((ligne.utilisateur, ligne.nom), (None, "partant"))
        self.assertFalse(self.aff.lignes.get().actif)
        self.pc.refresh_from_db()
        self.assertEqual(self.pc.statut, "EN_STOCK")
        self.assertTrue(HistoriqueEquipement.objects.filter(equipement=self.pc, description__contains="Matériel conservé").exists())
        # affectation partagée : conservée pour le collègue, qui devient bénéficiaire principal
        self.assertTrue(Affectation.objects.filter(pk=self.partagee.pk).exists())
        ligne = self.partagee.lignes_beneficiaires.get(utilisateur=self.collegue)
        self.assertTrue(ligne.principal)
        self.assertEqual(self.partagee.lignes_beneficiaires.get(utilisateur__isnull=True).nom, "partant")
        self.ecran.refresh_from_db()
        self.assertEqual(self.ecran.statut, "AFFECTE")
        self.assertEqual(Equipement.objects.count(), 2)

    def test_suppression_depuis_l_admin(self):
        admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(admin)
        url = f"/admin/comptes/utilisateur/{self.u.pk}/delete/"
        r = self.client.get(url)
        self.assertEqual(r.status_code, 200)
        self.assertNotContains(r, "protégés")  # pas d'objets protégés qui bloqueraient
        self.client.post(url, {"post": "yes"})
        self.assertFalse(Utilisateur.objects.filter(pk=self.u.pk).exists())
        self.assertEqual(Equipement.objects.count(), 2)


class OuEtEntitesTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="LNHC", nom="LNHC", type="DG")
        self.dre = Entite.objects.create(code="DR-EST", nom="Direction Régionale Est", type="DR", parent=self.dg)
        self.bejaia = Entite.objects.create(code="U-BEJAIA", nom="Unité Béjaia", type="UNITE", parent=self.dre)
        self.setif = Entite.objects.create(code="A-SETIF", nom="Antenne Setif", type="ANTENNE", parent=self.bejaia)

    def test_lecture_des_ou(self):
        dn = r"CN=Amrani\, Karim,OU=Antenne Sétif,OU=Unité Béjaia,OU=DRE,DC=lnhc,DC=adds"
        self.assertEqual(ad.unites_organisationnelles(dn), ["Antenne Sétif", "Unité Béjaia", "DRE"])

    def test_entite_depuis_l_ou_la_plus_precise(self):
        idx = ad.IndexEntites()
        trouve = lambda dn: ad._trouver_entite(Entree(distinguishedName=dn), idx)  # noqa: E731
        self.assertEqual(trouve("CN=a,OU=Antenne Sétif,OU=Unité Béjaia,DC=lnhc,DC=adds"), self.setif)
        self.assertEqual(trouve("CN=a,OU=UNITE BEJAIA,DC=lnhc,DC=adds"), self.bejaia)          # casse / accents
        self.assertEqual(trouve("CN=a,OU=Utilisateurs,OU=Direction Régionale Est,DC=lnhc,DC=adds"), self.dre)
        self.assertIsNone(trouve("CN=a,OU=Stagiaires,DC=lnhc,DC=adds"))

    def test_synchro_cree_et_rattache(self):
        u, _ = ad.maj_utilisateur(entree("k.amrani", "CN=K,OU=Unité Béjaia,DC=lnhc,DC=adds"))
        self.assertEqual((u.username, u.compte_ad, u.source, u.entite), ("k.amrani", "k.amrani", "AD", self.bejaia))
        self.assertFalse(u.has_usable_password())

    def test_compte_local_lie_garde_son_identifiant(self):
        admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        admin.compte_ad = "h.badi"
        admin.save()
        u, _ = ad.maj_utilisateur(entree("h.badi", "CN=H,OU=Antenne Setif,DC=lnhc,DC=adds"))
        self.assertEqual(u.pk, admin.pk)
        self.assertEqual((u.username, u.source, u.entite), ("admin", "LOCAL", self.setif))
        self.assertEqual(Utilisateur.objects.count(), 1)


@override_settings(AD_ENABLED=True)
class ConnexionAdTests(TestCase):
    def setUp(self):
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "secours-local-123")
        self.admin.compte_ad = "h.badi"
        self.admin.save()

    def test_compte_lie_se_connecte_avec_le_mot_de_passe_ad(self):
        with mock.patch("comptes.ad.verifier_mot_de_passe", side_effect=lambda c, p: c == "h.badi" and p == "MotDePasseAD") as v:
            self.assertEqual(authenticate(username="admin", password="MotDePasseAD"), self.admin)
            self.assertEqual(authenticate(username="H.Badi", password="MotDePasseAD"), self.admin)
            self.assertEqual(authenticate(username="LNHC\\h.badi", password="MotDePasseAD"), self.admin)
            self.assertIsNone(authenticate(username="admin", password="faux"))
            self.assertTrue(v.called)

    def test_secours_local_si_ad_injoignable(self):
        with mock.patch("comptes.ad.verifier_mot_de_passe", side_effect=OSError("DC injoignable")):
            self.assertEqual(authenticate(username="admin", password="secours-local-123"), self.admin)

    def test_compte_local_non_lie_inchange(self):
        Utilisateur.objects.create_user("local", password="local-123456")
        with mock.patch("comptes.ad.verifier_mot_de_passe") as v, mock.patch("comptes.ad.authentifier") as a:
            self.assertIsNotNone(authenticate(username="local", password="local-123456"))
            v.assert_not_called()
            a.assert_not_called()

    def test_ecran_active_directory(self):
        self.client.force_login(self.admin)
        self.assertContains(self.client.get("/active-directory/"), "ldaps://vm-dc01.lnhc.adds")
        self.client.post("/active-directory/", {"action": "enregistrer", "AD_SERVER": "ldaps://vm-dc01.lnhc.adds",
                                                "AD_DOMAIN": "lnhc.adds", "AD_BASE_DN": "DC=lnhc,DC=adds",
                                                "AD_BIND_USER": "svc-parcmaster", "AD_BIND_PASSWORD": "s3cret",
                                                "AD_USER_FILTER": "", "AD_ENABLED": "on"})
        self.assertEqual(Parametre.get("AD_BIND_USER"), "svc-parcmaster")
        self.assertEqual(Parametre.get("AD_BIND_PASSWORD"), "s3cret")
        self.assertIn("objectClass=user", Parametre.get("AD_USER_FILTER"))  # vide : valeur par défaut
        # mot de passe laissé vide : conservé
        self.client.post("/active-directory/", {"action": "enregistrer", "AD_SERVER": "ldaps://vm-dc01.lnhc.adds",
                                                "AD_BIND_USER": "svc-parcmaster", "AD_ENABLED": "on"})
        self.assertEqual(Parametre.get("AD_BIND_PASSWORD"), "s3cret")


class ReaffectationTests(TestCase):
    def setUp(self):
        from inventaire.models import Licence, LicenceAttribution, Logiciel
        from support.models import Ticket
        self.dg = Entite.objects.create(code="DG", nom="DG", type="DG")
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.pc = Equipement.objects.create(categorie=cat, entite=self.dg, statut="AFFECTE")
        self.ecran = Equipement.objects.create(categorie=cat, entite=self.dg, statut="AFFECTE")
        self.u = Utilisateur.objects.create_user("partant", password="x" * 12)
        self.repreneur = Utilisateur.objects.create_user("repreneur", password="x" * 12, first_name="Nadia")
        self.aff = SuppressionUtilisateurTests.affecter(self, self.pc, [self.u])
        self.partagee = SuppressionUtilisateurTests.affecter(self, self.ecran, [self.u, self.repreneur])
        lic = Licence.objects.create(logiciel=Logiciel.objects.create(nom="Office"), entite=self.dg)
        self.attr = LicenceAttribution.objects.create(licence=lic, utilisateur=self.u)
        self.ticket = Ticket.objects.create(titre="Panne", description="x", assigne_a=self.u)
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)
        self.url = f"/admin/comptes/utilisateur/{self.u.pk}/delete/"

    def test_ecran_propose_la_reaffectation(self):
        r = self.client.get(self.url)
        self.assertContains(r, "Réaffecter tout")
        self.assertContains(r, "repreneur")
        self.assertNotContains(r, f'<option value="{self.u.pk}">')
        self.assertEqual(r.context["a_transferer"], {"affectations": 2, "equipements": 2, "licences": 1, "tickets": 1})

    def test_suppression_avec_reaffectation(self):
        r = self.client.post(self.url, {"post": "yes", "reaffecter_a": self.repreneur.pk}, follow=True)
        self.assertFalse(Utilisateur.objects.filter(pk=self.u.pk).exists())
        self.assertContains(r, "Transféré à")
        self.aff.refresh_from_db()
        self.assertEqual(list(self.aff.lignes_beneficiaires.values_list("utilisateur", flat=True)), [self.repreneur.pk])
        self.assertEqual(self.partagee.lignes_beneficiaires.get().utilisateur, self.repreneur)  # pas de doublon
        self.assertTrue(self.partagee.lignes_beneficiaires.get().principal)
        self.pc.refresh_from_db()
        self.assertEqual(self.pc.statut, "AFFECTE")
        self.assertEqual(self.pc.affectation_active, self.aff)
        self.assertTrue(HistoriqueEquipement.objects.filter(equipement=self.pc, description__contains="transférée").exists())
        self.attr.refresh_from_db()
        self.ticket.refresh_from_db()
        self.assertEqual((self.attr.utilisateur, self.ticket.assigne_a), (self.repreneur, self.repreneur))

    def test_sans_destinataire_comportement_inchange(self):
        self.client.post(self.url, {"post": "yes", "reaffecter_a": ""})
        self.aff.refresh_from_db()
        self.assertEqual(self.aff.statut, "RESTITUEE")
        self.pc.refresh_from_db()
        self.assertEqual(self.pc.statut, "EN_STOCK")

    def test_destinataire_invalide_ne_supprime_rien(self):
        self.client.post(self.url, {"post": "yes", "reaffecter_a": "999999"})
        self.assertTrue(Utilisateur.objects.filter(pk=self.u.pk).exists())
        self.assertTrue(Affectation.objects.filter(pk=self.aff.pk).exists())


class GroupesStandardTests(TestCase):
    def test_groupes_crees_et_synchronises_avec_les_roles(self):
        from django.contrib.auth.models import Group
        from .groupes import GROUPES, creer_groupes
        from .models import Role, UtilisateurRole
        creer_groupes()
        self.assertEqual(set(Group.objects.values_list("name", flat=True)), set(GROUPES.values()))
        tech = Group.objects.get(name="Techniciens")
        codes = set(tech.permissions.values_list("codename", flat=True))
        self.assertIn("change_equipement", codes)
        self.assertNotIn("delete_equipement", codes)
        self.assertNotIn("change_parametre", codes)
        u = Utilisateur.objects.create_user("t", password="x" * 12)
        r = UtilisateurRole.objects.create(utilisateur=u, role=Role.TECHNICIEN)
        self.assertEqual(list(u.groups.values_list("name", flat=True)), ["Techniciens"])
        r.delete()
        self.assertFalse(u.groups.exists())
        self.client.force_login(Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12))
        self.assertContains(self.client.get("/admin/auth/group/"), "Gestionnaires de stock")
