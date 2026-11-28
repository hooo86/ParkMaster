import json
import tempfile
from datetime import timedelta

from django.core.files.storage import FileSystemStorage
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase, override_settings
from django.utils import timezone

from comptes.models import Role, Utilisateur, UtilisateurRole
from core.models import Entite
from inventaire.models import CategorieEquipement, Equipement, Famille, InstallationLogiciel, Logiciel
from notifications.models import NotificationEnvoi
from . import services, supervision
from .models import Agent, AlerteSupervision, Deploiement, Paquet, RegleSupervision, Tache

CLE = "cle-de-test-enrolement"


def rapport(cpu=10, ram=20, pct_disque=50, inventaire=None, services_=None):
    r = {"version_agent": "1.1.0", "os_version": "Windows 11 Pro", "utilisateur_connecte": "DOM\\agent",
         "mesures": {"cpu": cpu, "ram": ram, "services": services_ or {},
                     "disques": [{"volume": "C:", "total_go": 200, "libre_go": 200 * (1 - pct_disque / 100),
                                  "pct": pct_disque}]}}
    if inventaire is not None:
        r["inventaire"] = inventaire
    return r


@override_settings(POSTES_CLE_ENROLEMENT=CLE, POSTES_APPROBATION_AUTO=False,
                   EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend")
class AgentTests(TestCase):
    def setUp(self):
        self.dr = Entite.objects.create(code="DR-EST", nom="DR Est", type=Entite.Type.DR)
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.pc = Equipement.objects.create(categorie=cat, entite=self.dr, numero_serie="SN123")
        self.tech = Utilisateur.objects.create_user("tech", email="tech@exemple.dz", password="x" * 10)
        UtilisateurRole.objects.create(utilisateur=self.tech, role=Role.TECHNICIEN, entite=self.dr)
        RegleSupervision.objects.all().delete()

    def post(self, url, data, jeton=None):
        h = {"HTTP_AUTHORIZATION": f"Agent {jeton}"} if jeton else {}
        return self.client.post(url, json.dumps(data), content_type="application/json", **h)

    def enregistrer(self, approuver=True):
        r = self.post("/api/postes/enregistrer/", {"cle_enrolement": CLE, "hostname": "PC-EST-01", "os": "WINDOWS",
                                                   "numero_serie": "SN123"})
        self.assertEqual(r.status_code, 201, r.content)
        agent = Agent.objects.get()
        if approuver:
            agent.statut = Agent.Statut.ACTIF
            agent.save()
        return agent, r.json()["jeton"]

    # ------------------------------------------------------------------ enregistrement
    def test_enregistrement_refuse_sans_bonne_cle(self):
        r = self.post("/api/postes/enregistrer/", {"cle_enrolement": "mauvaise", "hostname": "X", "os": "WINDOWS"})
        self.assertEqual(r.status_code, 403)
        self.assertFalse(Agent.objects.exists())

    def test_enregistrement_rattache_equipement_et_attend_approbation(self):
        agent, jeton = self.enregistrer(approuver=False)
        self.assertEqual(agent.statut, Agent.Statut.EN_ATTENTE)
        self.assertEqual(agent.equipement, self.pc)
        self.assertEqual(agent.entite, self.dr)
        self.assertNotIn(jeton, agent.jeton_hash)
        # en attente : rapport accepté mais aucune tâche transmise
        r = self.post("/api/postes/rapport/", rapport(), jeton)
        self.assertEqual(r.json()["statut"], "EN_ATTENTE")
        self.assertEqual(r.json()["taches"], [])

    def test_jeton_invalide_ou_revoque(self):
        agent, jeton = self.enregistrer()
        self.assertEqual(self.post("/api/postes/rapport/", rapport(), "faux").status_code, 401)
        agent.statut = Agent.Statut.REVOQUE
        agent.save()
        self.assertEqual(self.post("/api/postes/rapport/", rapport(), jeton).status_code, 401)

    # ------------------------------------------------------------------ inventaire
    def test_rapport_et_inventaire(self):
        agent, jeton = self.enregistrer()
        logiciel = Logiciel.objects.create(nom="Mozilla Firefox")
        inv = {"processeur": "Intel i5", "ram_go": 16, "os": "Windows 11 Pro", "disques": [{"taille_go": 512}],
               "reseau": [{"mac": "AA:BB:CC:DD:EE:FF"}],
               "logiciels": [{"nom": "Mozilla Firefox (x64 fr)", "version": "133.0"}, {"nom": "7-Zip", "version": "24"}]}
        r = self.post("/api/postes/rapport/", rapport(cpu=42, inventaire=inv), jeton)
        self.assertEqual(r.status_code, 200)
        self.assertFalse(r.json()["inventaire_requis"])
        agent.refresh_from_db()
        self.assertEqual(agent.cpu, 42)
        self.assertEqual(agent.logiciels_detectes.count(), 2)
        self.pc.refresh_from_db()
        self.assertEqual(self.pc.hostname, "PC-EST-01")
        self.assertEqual(self.pc.adresse_mac, "AA:BB:CC:DD:EE:FF")
        self.assertEqual(self.pc.caracteristiques["RAM"], "16 Go")
        inst = InstallationLogiciel.objects.get(equipement=self.pc)
        self.assertEqual((inst.logiciel, inst.version), (logiciel, "133.0"))

    # ------------------------------------------------------------------ déploiement
    def test_deploiement_msi_cycle_complet(self):
        champ = Paquet._meta.get_field("fichier")
        ancien, dossier = champ.storage, tempfile.TemporaryDirectory()
        champ.storage = FileSystemStorage(location=dossier.name)
        self.addCleanup(dossier.cleanup)
        self.addCleanup(setattr, champ, "storage", ancien)
        agent, jeton = self.enregistrer()
        logiciel = Logiciel.objects.create(nom="7-Zip")
        p = Paquet(nom="7-Zip", version="24.08", methode=Paquet.Methode.MSI, logiciel=logiciel,
                   fichier=SimpleUploadedFile("7z.msi", b"contenu-msi"))
        p.full_clean()
        p.save()
        self.assertEqual(len(p.sha256), 64)
        d = Deploiement.objects.create(paquet=p)
        d.entites.add(self.dr)
        self.assertEqual(services.lancer_deploiement(d), 1)
        self.assertEqual(services.lancer_deploiement(d), 0)  # pas deux fois

        taches = self.post("/api/postes/rapport/", rapport(), jeton).json()["taches"]
        self.assertEqual(len(taches), 1)
        t = taches[0]
        self.assertEqual((t["type"], t["methode"], t["sha256"]), ("INSTALLER", "MSI", p.sha256))
        # une tâche transmise n'est pas renvoyée
        self.assertEqual(self.post("/api/postes/rapport/", rapport(), jeton).json()["taches"], [])
        # téléchargement de l'installateur
        f = self.client.get(t["fichier"].replace("http://localhost:8000", ""), HTTP_AUTHORIZATION=f"Agent {jeton}")
        self.assertEqual(b"".join(f.streaming_content), b"contenu-msi")
        self.assertEqual(self.client.get(t["fichier"].replace("http://localhost:8000", "")).status_code, 401)

        r = self.post(f"/api/postes/taches/{t['id']}/resultat/", {"reussie": True, "code_retour": 0, "sortie": "ok"}, jeton)
        self.assertEqual(r.status_code, 200)
        self.assertEqual(Tache.objects.get().statut, Tache.Statut.REUSSIE)
        self.assertTrue(InstallationLogiciel.objects.filter(equipement=self.pc, logiciel=logiciel).exists())
        self.assertEqual(d.bilan(), {"Réussie": 1})

    def test_paquet_linux_non_envoye_a_windows(self):
        agent, _ = self.enregistrer()
        p = Paquet.objects.create(nom="htop", methode=Paquet.Methode.APT, identifiant="htop")
        self.assertIsNone(services.creer_tache(agent, Tache.Type.INSTALLER, p))

    def test_taches_expirees(self):
        agent, _ = self.enregistrer()
        t = services.creer_tache(agent, Tache.Type.REDEMARRER)
        Tache.objects.filter(pk=t.pk).update(statut=Tache.Statut.ENVOYEE, date_envoi=timezone.now() - timedelta(hours=3))
        self.assertEqual(services.expirer_taches(), 1)

    # ------------------------------------------------------------------ supervision
    def test_alerte_disque_puis_retablissement(self):
        agent, jeton = self.enregistrer()
        RegleSupervision.objects.create(nom="Disque", metrique="DISQUE", seuil=90, occurrences=2)
        self.post("/api/postes/rapport/", rapport(pct_disque=95), jeton)
        self.assertFalse(AlerteSupervision.objects.exists())  # 1 seul relevé au-delà du seuil
        with self.captureOnCommitCallbacks(execute=True):
            self.post("/api/postes/rapport/", rapport(pct_disque=96), jeton)
        alerte = AlerteSupervision.objects.get()
        self.assertTrue(alerte.ouverte)
        self.assertIn("96 %", alerte.message)
        self.assertTrue(NotificationEnvoi.objects.filter(code_evenement="POSTE_ALERTE", destinataire="tech@exemple.dz").exists())
        self.post("/api/postes/rapport/", rapport(pct_disque=97), jeton)
        self.assertEqual(AlerteSupervision.objects.count(), 1)  # pas de doublon
        with self.captureOnCommitCallbacks(execute=True):
            self.post("/api/postes/rapport/", rapport(pct_disque=50), jeton)
        alerte.refresh_from_db()
        self.assertFalse(alerte.ouverte)
        self.assertTrue(NotificationEnvoi.objects.filter(code_evenement="POSTE_RETABLI").exists())

    def test_service_surveille(self):
        agent, jeton = self.enregistrer()
        RegleSupervision.objects.create(nom="Defender", metrique="SERVICE", service="WinDefend", occurrences=1, os="WINDOWS")
        r = self.post("/api/postes/rapport/", rapport(), jeton)
        self.assertEqual(r.json()["services_surveilles"], ["WinDefend"])
        self.post("/api/postes/rapport/", rapport(services_={"WinDefend": "Stopped"}), jeton)
        self.assertTrue(AlerteSupervision.objects.filter(date_fin__isnull=True).exists())

    def test_hors_ligne_avec_ticket(self):
        agent, jeton = self.enregistrer()
        RegleSupervision.objects.create(nom="Sans contact", metrique="HORS_LIGNE", seuil=60, creer_ticket=True)
        self.post("/api/postes/rapport/", rapport(), jeton)
        Agent.objects.filter(pk=agent.pk).update(dernier_contact=timezone.now() - timedelta(hours=2))
        self.assertEqual(supervision.verifier_hors_ligne(), 1)
        self.assertEqual(supervision.verifier_hors_ligne(), 0)
        alerte = AlerteSupervision.objects.get()
        self.assertIsNotNone(alerte.ticket)
        self.post("/api/postes/rapport/", rapport(), jeton)  # le poste revient
        alerte.refresh_from_db()
        self.assertFalse(alerte.ouverte)


@override_settings(POSTES_CLE_ENROLEMENT=CLE)
class AdminTests(TestCase):
    def test_pages_admin(self):
        admin_ = Utilisateur.objects.create_superuser("admin", "admin@exemple.dz", "x" * 10)
        self.client.force_login(admin_)
        dr = Entite.objects.create(code="DR", nom="DR", type=Entite.Type.DR)
        agent, _ = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": "PC1", "os": "WINDOWS"})
        agent.entite, agent.statut = dr, Agent.Statut.ACTIF
        agent.save()
        services.traiter_rapport(agent, rapport(inventaire={"processeur": "i5", "logiciels": [{"nom": "7-Zip"}]}))
        p = Paquet.objects.create(nom="Firefox", methode=Paquet.Methode.WINGET, identifiant="Mozilla.Firefox")
        d = Deploiement.objects.create(paquet=p)
        d.agents.add(agent)
        services.lancer_deploiement(d)
        regle = RegleSupervision.objects.filter(metrique="DISQUE").first()
        supervision.ouvrir(regle, agent, 95)
        for url in ["/admin/postes/agent/", f"/admin/postes/agent/{agent.pk}/change/", "/admin/postes/paquet/add/",
                    "/admin/postes/deploiement/", f"/admin/postes/deploiement/{d.pk}/change/",
                    f"/admin/postes/deploiement/add/?agents={agent.pk}", "/admin/postes/tache/",
                    f"/admin/postes/tache/{d.taches.first().pk}/change/", "/admin/postes/alertesupervision/?ouverte=1",
                    "/admin/postes/reglesupervision/", "/admin/postes/logicieldetecte/", "/admin/postes/releve/"]:
            self.assertEqual(self.client.get(url).status_code, 200, url)
        r = self.client.post("/admin/postes/agent/", {"action": "deployer", "_selected_action": [agent.pk]})
        self.assertEqual(r.status_code, 302)
        self.assertIn(f"agents={agent.pk}", r.url)
        self.client.post("/admin/postes/agent/", {"action": "redemarrer", "_selected_action": [agent.pk]})
        self.assertTrue(Tache.objects.filter(type=Tache.Type.REDEMARRER).exists())


@override_settings(POSTES_CLE_ENROLEMENT=CLE)
class RattachementTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        self.u = Entite.objects.create(code="U-A", nom="Unité A", type=Entite.Type.DR, parent=self.dg)
        self.cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")

    def agent(self, hostname="PC-COMPTA", serie="", **inv):
        a, _ = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": hostname, "os": "WINDOWS", "numero_serie": serie})
        a.statut = Agent.Statut.ACTIF
        a.save()
        return a

    def test_serie_bidon_ignoree_nom_d_hote_utilise(self):
        Equipement.objects.create(categorie=self.cat, entite=self.u, numero_serie="To be filled by O.E.M.")
        e = Equipement.objects.create(categorie=self.cat, entite=self.u, hostname="pc-compta")
        a = self.agent(serie="To be filled by O.E.M.")
        self.assertEqual((a.equipement, a.entite), (e, self.u))

    def test_correspondance_ambigue_non_rattachee(self):
        Equipement.objects.create(categorie=self.cat, entite=self.u, numero_serie="DUP123")
        Equipement.objects.create(categorie=self.cat, entite=self.u, numero_serie="DUP123")
        self.assertIsNone(self.agent(hostname="AUTRE", serie="DUP123").equipement)

    def test_rattachement_au_contact_suivant(self):
        a = self.agent(hostname="PC-NOUVEAU")
        self.assertIsNone(a.equipement)
        # l'équipement est saisi après l'installation de l'agent ; l'inventaire donne la MAC
        e = Equipement.objects.create(categorie=self.cat, entite=self.u, adresse_mac="AA:BB:CC:00:11:22")
        services.traiter_rapport(a, rapport(inventaire={"numero_serie": "SN-X", "reseau": [{"mac": "AA:BB:CC:00:11:22"}]}))
        a.refresh_from_db()
        self.assertEqual((a.equipement, a.entite, a.numero_serie), (e, self.u, "SN-X"))
        e.refresh_from_db()
        self.assertEqual(e.hostname, "PC-NOUVEAU")  # l'inventaire a mis la fiche à jour dans la foulée

    def test_action_et_filtre_admin(self):
        a = self.agent(hostname="PC-SEUL")
        e = Equipement.objects.create(categorie=self.cat, entite=self.u, hostname="PC-SEUL")
        self.client.force_login(Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12))
        self.assertContains(self.client.get("/admin/postes/agent/?lie=non"), "PC-SEUL")
        self.client.post("/admin/postes/agent/", {"action": "rattacher_auto", "_selected_action": [a.pk]})
        a.refresh_from_db()
        self.assertEqual(a.equipement, e)
        self.assertNotContains(self.client.get("/admin/postes/agent/?lie=non"), "PC-SEUL")
