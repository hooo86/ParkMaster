from datetime import date, timedelta
from decimal import Decimal

from django.core import mail
from django.test import TestCase
from django.utils import timezone

from comptes.models import Role, Utilisateur, UtilisateurRole
from core.models import Entite
from inventaire.models import Fournisseur
from notifications.alertes import alertes_internet
from notifications.models import NotificationEnvoi
from .models import ConnexionInternet, PaiementAbonnement, ajouter_mois


class ConnexionTests(TestCase):
    def setUp(self):
        self.dr = Entite.objects.create(code="DR-A", nom="DR A", type=Entite.Type.DR, email="dr-a@exemple.dz")
        self.autre = Entite.objects.create(code="DR-B", nom="DR B", type=Entite.Type.DR)
        self.op = Fournisseur.objects.create(nom="Algérie Télécom")
        self.aujourd_hui = timezone.localdate()
        self.c = ConnexionInternet.objects.create(
            libelle="Fibre DR A", operateur=self.op, entite=self.dr, numero_telephone="021 00 00 00",
            adresse_ip="41.0.0.10", ip_fixe=True, cout=Decimal("6000"), periodicite=3,
            date_expiration=self.aujourd_hui + timedelta(days=7), mot_de_passe="secret")
        self.admin_dr = Utilisateur.objects.create_user("admin", password="x" * 12, email="admin@exemple.dz")
        UtilisateurRole.objects.create(utilisateur=self.admin_dr, role=Role.ADMIN_DR, entite=self.dr)

    def test_ajouter_mois(self):
        self.assertEqual(ajouter_mois(date(2026, 1, 31), 1), date(2026, 2, 28))
        self.assertEqual(ajouter_mois(date(2026, 11, 15), 3), date(2027, 2, 15))

    def test_couts(self):
        self.assertEqual(self.c.cout_mensuel, Decimal("2000.00"))
        self.assertEqual(self.c.cout_annuel, Decimal("24000"))

    def test_paiement_prolonge_l_abonnement(self):
        fin_actuelle = self.c.date_expiration
        p = PaiementAbonnement.objects.create(connexion=self.c)
        self.assertEqual(p.montant, Decimal("6000"))
        self.assertEqual(p.periode_debut, fin_actuelle + timedelta(days=1))
        self.assertEqual(p.periode_fin, ajouter_mois(p.periode_debut, 3) - timedelta(days=1))
        self.c.refresh_from_db()
        self.assertEqual(self.c.date_expiration, p.periode_fin)
        # Annulation du dernier paiement : retour à l'échéance précédente
        p.delete()
        self.c.refresh_from_db()
        self.assertEqual(self.c.date_expiration, fin_actuelle)

    def test_paiement_d_une_periode_ancienne_ne_raccourcit_pas(self):
        fin = self.c.date_expiration
        PaiementAbonnement.objects.create(connexion=self.c, periode_debut=date(2020, 1, 1), periode_fin=date(2020, 3, 31))
        self.c.refresh_from_db()
        self.assertEqual(self.c.date_expiration, fin)

    def test_mot_de_passe_chiffre(self):
        from django.db import connection
        with connection.cursor() as cur:
            cur.execute("SELECT mot_de_passe FROM internet_connexioninternet WHERE id = %s", [self.c.pk])
            brut = cur.fetchone()[0]
        self.assertNotIn("secret", brut)
        self.assertEqual(ConnexionInternet.objects.get(pk=self.c.pk).mot_de_passe, "secret")

    def _alertes(self, jour):
        with self.captureOnCommitCallbacks(execute=True):
            return alertes_internet(jour)

    def test_alerte_avant_expiration_sans_doublon(self):
        self.assertGreater(self._alertes(self.aujourd_hui), 0)
        self.assertTrue(any("expire dans 7 jour" in m.subject for m in mail.outbox))
        self.assertIn("admin@exemple.dz", [m.to[0] for m in mail.outbox])
        n = len(mail.outbox)
        self._alertes(self.aujourd_hui)  # deuxième passage le même jour : rien de plus
        self.assertEqual(len(mail.outbox), n)
        # Jour sans rappel prévu (J-6) : rien
        self._alertes(self.aujourd_hui + timedelta(days=1))
        self.assertEqual(len(mail.outbox), n)

    def test_relances_apres_expiration_et_arret_apres_paiement(self):
        lendemain = self.c.date_expiration + timedelta(days=1)
        self._alertes(lendemain)
        self.assertTrue(any("expiré depuis 1 jour" in m.subject for m in mail.outbox))
        n = len(mail.outbox)
        self._alertes(lendemain + timedelta(days=1))  # relance tous les 2 jours
        self.assertEqual(len(mail.outbox), n)
        self._alertes(lendemain + timedelta(days=2))
        self.assertGreater(len(mail.outbox), n)
        PaiementAbonnement.objects.create(connexion=self.c)
        n = len(mail.outbox)
        self._alertes(lendemain + timedelta(days=4))
        self.assertEqual(len(mail.outbox), n)

    def test_connexion_resiliee_sans_alerte(self):
        self.c.statut = ConnexionInternet.Statut.RESILIEE
        self.c.save()
        self.assertEqual(self._alertes(self.aujourd_hui), 0)
        self.assertFalse(NotificationEnvoi.objects.exists())

    def test_admin_liste_fiche_et_perimetre(self):
        ConnexionInternet.objects.create(libelle="4G DR B", entite=self.autre, cout=Decimal("1000"))
        self.client.force_login(self.admin_dr)
        r = self.client.get("/admin/internet/connexioninternet/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Fibre DR A")
        self.assertNotContains(r, "4G DR B")
        self.assertContains(r, "dans 7 j")
        r = self.client.get(f"/admin/internet/connexioninternet/{self.c.pk}/change/")
        self.assertEqual(r.status_code, 200)
        self.assertContains(r, "Prochain paiement")
        r = self.client.get("/")
        self.assertContains(r, "Internet Fibre DR A")
        self.assertEqual(self.client.get("/admin/internet/paiementabonnement/").status_code, 200)

    def test_saisie_paiement_dans_la_fiche(self):
        self.client.force_login(self.admin_dr)
        url = f"/admin/internet/connexioninternet/{self.c.pk}/change/"
        data = {
            "libelle": self.c.libelle, "type": self.c.type, "statut": self.c.statut, "operateur": self.op.pk,
            "entite": self.dr.pk, "numero_telephone": self.c.numero_telephone, "adresse_ip": "41.0.0.10",
            "ip_fixe": "on", "cout": "6000", "periodicite": "3", "mot_de_passe": "secret",
            "date_expiration": self.c.date_expiration.isoformat(),
            "paiements-TOTAL_FORMS": "1", "paiements-INITIAL_FORMS": "0",
            "paiements-MIN_NUM_FORMS": "0", "paiements-MAX_NUM_FORMS": "1000",
            "paiements-0-date_paiement": self.aujourd_hui.isoformat(), "paiements-0-mode": "VIREMENT",
            "paiements-0-reference": "FAC-001",
        }
        r = self.client.post(url, data)
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context["adminform"].form.errors)
        p = self.c.paiements.get()
        self.assertEqual(p.reference, "FAC-001")
        self.assertEqual(p.created_by, self.admin_dr)
        self.c.refresh_from_db()
        self.assertEqual(self.c.date_expiration, p.periode_fin)

    def test_action_paiement_et_export(self):
        self.client.force_login(self.admin_dr)
        url = "/admin/internet/connexioninternet/"
        r = self.client.post(url, {"action": "payer_periode_suivante", "_selected_action": [self.c.pk]})
        self.assertEqual(r.status_code, 302)
        self.assertEqual(self.c.paiements.count(), 1)
        r = self.client.post(url, {"action": "exporter_csv", "_selected_action": [self.c.pk]})
        self.assertContains(r, "Fibre DR A")
        self.assertNotContains(r, "secret")

    def test_technicien_lecture_seule(self):
        tech = Utilisateur.objects.create_user("tech", password="x" * 12)
        UtilisateurRole.objects.create(utilisateur=tech, role=Role.TECHNICIEN, entite=self.dr)
        self.client.force_login(tech)
        self.assertEqual(self.client.get("/admin/internet/connexioninternet/").status_code, 200)
        self.assertEqual(self.client.get("/admin/internet/connexioninternet/add/").status_code, 403)
