"""Raccourci sur le Bureau, accès distant (Assistance / Bureau à distance) et mise à jour de l'agent."""
import base64
import json

from django.test import TestCase, override_settings

from comptes.models import Utilisateur
from core.models import Entite, JournalAudit
from . import services
from .models import Agent, Paquet, Tache

CLE = "cle-test"


@override_settings(POSTES_CLE_ENROLEMENT=CLE, ALLOWED_HOSTS=["*"])
class AccesDistantTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        self.agent, self.jeton = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": "PC-01", "os": "WINDOWS"})
        Agent.objects.filter(pk=self.agent.pk).update(statut=Agent.Statut.ACTIF, entite=self.dg, version_agent="1.1.0",
                                                     inventaire={"domaine": "lnhc.adds"})
        self.agent.refresh_from_db()
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)

    def rapport(self, **donnees):
        r = self.client.post("/api/postes/rapport/", json.dumps({"mesures": {}, **donnees}),
                             content_type="application/json", HTTP_AUTHORIZATION=f"Agent {self.jeton}",
                             HTTP_HOST="parkmaster.lnhc.dz:8443", HTTP_X_FORWARDED_PROTO="https")
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_consignes_et_etat_rapporte(self):
        rep = self.rapport()
        self.assertEqual(rep["acces_distant"], {"assistance": True, "groupes": [], "rdp": False})
        self.assertEqual(rep["agent"]["version"], services.script_agent("WINDOWS")["version"])
        self.assertTrue(rep["agent"]["url"].startswith("https://parkmaster.lnhc.dz:8443/api/postes/agent/script/"))
        self.rapport(acces_distant={"assistance": True, "rdp": False, "rdp_disponible": True, "erreur": ""})
        self.agent.refresh_from_db()
        self.assertTrue(self.agent.acces_distant["assistance"])
        # le script servi correspond à l'empreinte annoncée
        r = self.client.get("/api/postes/agent/script/", HTTP_AUTHORIZATION=f"Agent {self.jeton}")
        import hashlib
        self.assertEqual(hashlib.sha256(r.content).hexdigest(), rep["agent"]["sha256"])

    def test_prendre_la_main_et_rdp(self):
        r = self.client.get(f"/postes/{self.agent.pk}/prendre-la-main/")
        self.assertContains(r, "parcmaster://assistance/PC-01.lnhc.adds")
        self.assertContains(r, "msra.exe /offerRA PC-01.lnhc.adds")
        self.assertTrue(JournalAudit.objects.filter(description__startswith="Prise en main").exists())
        # Bureau à distance : activation demandée sur ce poste, puis fichier .rdp
        self.client.post(f"/postes/{self.agent.pk}/bureau-a-distance/", {"autoriser": "1"})
        self.agent.refresh_from_db()
        self.assertTrue(self.agent.rdp_autorise)
        self.assertTrue(self.rapport()["acces_distant"]["rdp"])
        r = self.client.get(f"/postes/{self.agent.pk}/bureau-a-distance/?fichier=rdp")
        self.assertIn("full address:s:PC-01.lnhc.adds", r.content.decode("utf-16"))
        # le lanceur du technicien
        r = self.client.get("/postes/Installer-Lanceur-ParcMaster.ps1")
        self.assertIn("msra.exe", r.content.decode("utf-8-sig"))
        # boutons sur la fiche du poste
        self.assertContains(self.client.get(f"/admin/postes/agent/{self.agent.pk}/change/"), "Prendre la main")

    def test_acces_refuse_hors_role(self):
        u = Utilisateur.objects.create_user("lecteur", password="x" * 12)
        self.client.force_login(u)
        self.assertIn(self.client.get(f"/postes/{self.agent.pk}/prendre-la-main/").status_code, (302, 403))

    def test_mise_a_jour_des_anciens_agents(self):
        Agent.objects.filter(pk=self.agent.pk).update(version_agent="1.0.0")
        self.rapport()
        t = Tache.objects.get(agent=self.agent, paquet__nom="Agent ParcInfo (mise à jour)")
        self.assertEqual(t.statut, Tache.Statut.ENVOYEE)  # remise dans la même réponse
        # le script embarque l'agent complet
        b64 = t.paquet.script.split("$b64 = '")[1].split("'")[0]
        self.assertEqual(base64.b64decode(b64), services.script_agent("WINDOWS")["contenu"])
        self.assertFalse(t.paquet.actif)  # pas proposé dans les déploiements
        self.rapport()
        self.assertEqual(Tache.objects.filter(agent=self.agent, paquet=t.paquet).count(), 1)  # pas de doublon

    def test_raccourci_transmis_avec_la_tache(self):
        p = Paquet.objects.create(nom="Mailcraft", methode=Paquet.Methode.WINGET, identifiant="mailcraft",
                                  raccourci_bureau=True)
        services.creer_tache(self.agent, Tache.Type.INSTALLER, p)
        t = self.rapport()["taches"][0]
        self.assertEqual(t["raccourci"], {"nom": "Mailcraft", "cible": "", "recherche": "Mailcraft"})

    def test_raccourci_refuse_hors_windows(self):
        from django.core.exceptions import ValidationError
        p = Paquet(nom="htop", methode=Paquet.Methode.APT, identifiant="htop", raccourci_bureau=True)
        with self.assertRaises(ValidationError):
            p.full_clean()

    def test_lanceur_cmd_telechargeable(self):
        import base64
        r = self.client.get("/postes/Installer-Lanceur-ParcMaster.cmd")
        self.assertEqual(r["Content-Disposition"], 'attachment; filename="Installer-Lanceur-ParcMaster.cmd"')
        texte = r.content.decode("ascii")
        self.assertTrue(texte.startswith("@echo off"))
        self.assertLess(max(len(l) for l in texte.splitlines()), 8191)  # limite d'une ligne de cmd.exe
        code = texte.split("-EncodedCommand ")[1].split()[0]
        script = base64.b64decode(code).decode("utf-16-le")
        self.assertIn("$Desinstaller = $false", script)
        self.assertIn("msra.exe", script)
        self.assertContains(self.client.get(f"/postes/{self.agent.pk}/prendre-la-main/"), "Installer-Lanceur-ParcMaster.cmd")
