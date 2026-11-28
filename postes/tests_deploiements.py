"""Actions globales (liste) et individuelles (fiche) sur les déploiements."""
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from comptes.models import Utilisateur
from core.models import Entite
from . import services
from .models import Agent, Deploiement, Paquet, Tache

CLE = "cle-test"


@override_settings(POSTES_CLE_ENROLEMENT=CLE)
class ActionsDeploiementTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        self.agents = [self.agent(f"PC-{i}") for i in range(2)]
        self.paquet = Paquet.objects.create(nom="7-Zip", methode=Paquet.Methode.WINGET, identifiant="7zip.7zip")
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)
        # déploiement planifié dans une semaine, sur toute l'entité
        self.d = Deploiement.objects.create(paquet=self.paquet, date_planifiee=timezone.now() + timedelta(days=7))
        self.d.entites.add(self.dg)

    def agent(self, nom):
        a, _ = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": nom, "os": "WINDOWS"})
        a.statut, a.entite = Agent.Statut.ACTIF, self.dg
        a.save()
        return a

    def action(self, nom, **donnees):
        return self.client.post(f"/admin/postes/deploiement/{self.d.pk}/action/{nom}/", donnees)

    def test_action_globale_lancer_maintenant(self):
        self.client.post("/admin/postes/deploiement/", {"action": "lancer_maintenant", "_selected_action": [self.d.pk]})
        self.d.refresh_from_db()
        self.assertIsNotNone(self.d.date_lancement)  # lancé sans attendre la date planifiée
        self.assertEqual(self.d.taches.count(), 2)

    def test_lancer_met_a_jour_dates_et_statut(self):
        self.assertEqual(services.EtatDeploiement(self.d).code, "planifie")
        services.lancer_maintenant(self.d, self.admin)
        self.d.refresh_from_db()
        self.assertLessEqual(self.d.date_planifiee, timezone.now())  # la planification future est consommée
        e = services.EtatDeploiement(self.d)
        self.assertEqual((e.code, e.attente, e.pourcentage), ("en_cours", 2, 0))
        t1, t2 = self.d.taches.all()
        Tache.objects.filter(pk=t1.pk).update(statut=Tache.Statut.REUSSIE)
        Tache.objects.filter(pk=t2.pk).update(statut=Tache.Statut.ECHEC)
        e = services.EtatDeploiement(self.d)
        self.assertEqual((e.code, e.pourcentage), ("echecs", 100))
        # « Relancer » sur un déploiement déjà lancé : seul le poste en échec repart, la date de lancement bouge
        avant = self.d.date_lancement
        self.assertEqual(services.lancer_maintenant(self.d, self.admin), 1)
        self.d.refresh_from_db()
        self.assertGreater(self.d.date_lancement, avant)
        e = services.EtatDeploiement(self.d)  # calculé sur la dernière tentative de chaque poste
        self.assertEqual((e.code, e.reussies, e.echecs, e.attente), ("en_cours", 1, 0, 1))
        r = self.client.get(f"/admin/postes/deploiement/{self.d.pk}/change/")
        self.assertContains(r, "Avancement par poste")
        self.assertContains(r, "2 tentatives")
        self.assertContains(self.client.get("/admin/postes/deploiement/"), "En cours")

    def test_aucun_poste_cible(self):
        Agent.objects.update(statut=Agent.Statut.EN_ATTENTE)
        r = self.client.post("/admin/postes/deploiement/", {"action": "lancer_maintenant",
                                                            "_selected_action": [self.d.pk]}, follow=True)
        self.assertContains(r, "aucun poste ciblé")
        self.d.refresh_from_db()
        self.assertEqual(services.EtatDeploiement(self.d).code, "aucun")

    def test_boutons_de_la_fiche(self):
        url = f"/admin/postes/deploiement/{self.d.pk}/change/"
        self.assertContains(self.client.get(url), "Lancer maintenant")
        self.action("lancer")
        self.assertEqual(self.d.taches.count(), 2)
        self.assertContains(self.client.get(url), "Relancer")  # le bouton reste visible après le lancement
        # un nouveau poste arrive dans l'entité : « Relancer » ne crée que sa tâche
        self.agent("PC-NOUVEAU")
        self.assertContains(self.client.get(url), "Relancer (1 poste)")
        self.action("lancer")
        self.assertEqual(self.d.taches.count(), 3)
        self.action("lancer")
        self.assertEqual(self.d.taches.count(), 3)  # pas de doublon
        # échec sur un poste : relance individuelle depuis le tableau « résultat par poste »
        t = self.d.taches.first()
        Tache.objects.filter(pk=t.pk).update(statut=Tache.Statut.ECHEC)
        r = self.client.get(url)
        self.assertContains(r, "Relancer les échecs (1)")
        self.assertContains(r, 'name="tache"')
        self.action("relancer-poste", tache=t.pk)
        self.assertEqual(self.d.taches.filter(agent=t.agent, statut=Tache.Statut.EN_ATTENTE).count(), 1)
        # annulation des tâches pas encore transmises
        self.action("annuler")
        self.assertFalse(self.d.taches.filter(statut=Tache.Statut.EN_ATTENTE).exists())

    def test_droits(self):
        tech = Utilisateur.objects.create_user("tech", password="x" * 12)
        self.client.force_login(tech)
        self.assertIn(self.action("lancer").status_code, (302, 403))
        self.assertFalse(self.d.taches.exists())

    def test_deploiement_lance_reste_modifiable(self):
        services.lancer_maintenant(self.d, self.admin)
        a0, a1 = self.agents
        Tache.objects.filter(agent=a0).update(statut=Tache.Statut.REUSSIE)
        # la cible passe de « toute l'entité DG » à « PC-1 seulement » : la tâche en attente de PC-0... est déjà réussie,
        # on ajoute un nouveau poste explicitement et on retire l'entité
        nouveau = self.agent("PC-AJOUT")
        url = f"/admin/postes/deploiement/{self.d.pk}/change/"
        r = self.client.get(url)
        self.assertContains(r, 'name="agents"')  # les champs sont éditables après lancement
        r = self.client.post(url, {"nom": "Renommé", "paquet": self.paquet.pk, "action": "INSTALLER",
                                   "agents": [nouveau.pk], "date_planifiee_0": "", "date_planifiee_1": "",
                                   "taches-TOTAL_FORMS": "0", "taches-INITIAL_FORMS": "0"})
        self.assertEqual(r.status_code, 302, getattr(r, "context", None) and r.context.get("errors"))
        self.d.refresh_from_db()
        self.assertEqual(self.d.nom, "Renommé")
        self.assertTrue(self.d.taches.filter(agent=nouveau, statut=Tache.Statut.EN_ATTENTE).exists())
        # PC-1 n'est plus ciblé : sa tâche en attente est annulée ; la réussite de PC-0 est conservée
        self.assertEqual(self.d.taches.get(agent=a1).statut, Tache.Statut.ANNULEE)
        self.assertEqual(self.d.taches.get(agent=a0).statut, Tache.Statut.REUSSIE)

    def test_bouton_colonnes_dans_entete_et_double_clic(self):
        r = self.client.get("/admin/postes/deploiement/")
        self.assertContains(r, 'class="outil-colonnes"')
        self.assertContains(r, "js/lignes.js")

    @override_settings(ALLOWED_HOSTS=["*"])
    def test_rapport_robuste_et_url_du_fichier(self):
        """Caractères nuls (registre Windows) et inventaire en erreur ne bloquent pas la remise des tâches ;
        l'URL de l'installateur reprend l'adresse (nom + port) par laquelle le poste joint le serveur."""
        import json
        from unittest import mock
        from django.core.files.base import ContentFile
        a, jeton = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": "PC-MSI", "os": "WINDOWS"})
        Agent.objects.filter(pk=a.pk).update(statut=Agent.Statut.ACTIF)
        msi = Paquet(nom="Outil", methode=Paquet.Methode.MSI)
        msi.fichier.save("outil.msi", ContentFile(b"MSI"), save=False)
        msi.save()
        self.addCleanup(msi.fichier.delete, False)
        a.refresh_from_db()
        services.creer_tache(a, Tache.Type.INSTALLER, msi)
        nul = chr(0)
        corps = {"mesures": {"cpu": 5}, "utilisateur_connecte": "lnhc" + nul,
                 "inventaire": {"logiciels": [{"nom": "Pilote" + nul, "version": "1" + nul}], "reseau": []}}
        with mock.patch("postes.services.enregistrer_inventaire", side_effect=RuntimeError("panne")):
            r = self.client.post("/api/postes/rapport/", json.dumps(corps), content_type="application/json",
                                 HTTP_AUTHORIZATION=f"Agent {jeton}", HTTP_HOST="parkmaster.lnhc.dz:8443",
                                 HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual(r.status_code, 200)
        taches = r.json()["taches"]
        self.assertEqual(len(taches), 1)
        self.assertTrue(taches[0]["fichier"].startswith("https://parkmaster.lnhc.dz:8443/api/postes/taches/"))
        a.refresh_from_db()
        self.assertEqual(a.utilisateur_connecte, "lnhc")

    def test_code_msi_explique(self):
        msi = Paquet.objects.create(nom="Outil", methode=Paquet.Methode.MSI)
        t = Tache.objects.create(agent=self.agents[0], type=Tache.Type.INSTALLER, paquet=msi, deploiement=self.d,
                                 statut=Tache.Statut.ECHEC, code_retour=1633)
        self.assertIn("architecture", services.expliquer_code(t))
        self.d.paquet = msi
        self.d.date_lancement = timezone.now()
        self.d.save()
        self.assertContains(self.client.get(f"/admin/postes/deploiement/{self.d.pk}/change/"), "type de processeur")

    def test_remplacer_fichier_meme_si_effacer_coche(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        msi = Paquet(nom="Mailcraft", methode=Paquet.Methode.MSI)
        from django.core.files.base import ContentFile
        msi.fichier.save("mailcraft-windows-arm64.msi", ContentFile(b"ARM"), save=False)
        msi.save()
        ancien = msi.fichier.name
        url = f"/admin/postes/paquet/{msi.pk}/change/"
        r = self.client.post(url, {"nom": "Mailcraft", "version": "", "methode": "MSI", "identifiant": "",
                                   "fichier": SimpleUploadedFile("mailcraft-windows-x64.msi", b"X64"),
                                   "fichier-clear": "on", "arguments": "", "script": "", "commande_desinstallation": "",
                                   "codes_succes": "0", "delai_minutes": "30", "actif": "on"})
        self.assertEqual(r.status_code, 302, r.content[:3000] if r.status_code == 200 else "")
        msi.refresh_from_db()
        self.addCleanup(msi.fichier.delete, False)
        self.assertIn("x64", msi.fichier.name)
        self.assertFalse(msi.fichier.storage.exists(ancien))  # l'ancien installateur est supprimé
        import hashlib
        self.assertEqual(msi.sha256, hashlib.sha256(b"X64").hexdigest())
