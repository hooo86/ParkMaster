"""Actualisation d'un équipement, détection des changements de configuration, prêts en retard."""
import json
from datetime import timedelta

from django.test import TestCase, override_settings
from django.utils import timezone

from comptes.models import Utilisateur
from core.models import Entite
from inventaire.models import CategorieEquipement, Equipement, Famille
from . import services
from .models import Agent, ChangementConfiguration, Tache

CLE = "cle-test"


def inventaire(ram=8, logiciels=(("Firefox", "120"), ("7-Zip", "23"))):
    return {"processeur": "Intel Core i5", "ram_go": ram, "os": "Windows 11 Pro",
            "disques": [{"modele": "SSD", "taille_go": 256}], "reseau": [{"mac": "AA:BB:CC:DD:EE:FF", "ip": "10.0.0.1"}],
            "logiciels": [{"nom": n, "version": v} for n, v in logiciels]}


@override_settings(POSTES_CLE_ENROLEMENT=CLE, ALLOWED_HOSTS=["*"])
class ChangementsTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        cat = CategorieEquipement.objects.create(code="PC", libelle="PC", famille=Famille.POSTE, prefixe_inventaire="PC")
        self.e = Equipement.objects.create(categorie=cat, entite=self.dg)
        self.agent, self.jeton = services.enregistrer_agent({"cle_enrolement": CLE, "hostname": "PC-01", "os": "WINDOWS"})
        Agent.objects.filter(pk=self.agent.pk).update(statut=Agent.Statut.ACTIF, entite=self.dg, equipement=self.e,
                                                     version_agent="1.1.0")
        self.admin = Utilisateur.objects.create_superuser("admin", "a@lnhc.dz", "x" * 12)
        self.client.force_login(self.admin)

    def rapport(self, inv):
        r = self.client.post("/api/postes/rapport/", json.dumps({"mesures": {}, "inventaire": inv}),
                             content_type="application/json", HTTP_AUTHORIZATION=f"Agent {self.jeton}")
        self.assertEqual(r.status_code, 200)
        return r.json()

    def test_premier_inventaire_sans_alerte_puis_changements_detectes(self):
        self.rapport(inventaire())
        self.assertFalse(ChangementConfiguration.objects.exists())
        # même inventaire, avec seulement une IP différente : pas de changement
        inv = inventaire()
        inv["reseau"][0]["ip"] = "10.0.0.99"
        self.rapport(inv)
        self.assertFalse(ChangementConfiguration.objects.exists())
        # barrette de mémoire ajoutée, logiciel installé, un autre retiré, un mis à jour
        self.rapport(inventaire(ram=16, logiciels=(("Firefox", "121"), ("VLC", "3.0"))))
        c = ChangementConfiguration.objects.get()
        self.assertEqual(c.equipement, self.e)
        self.assertEqual(c.materiel, [{"champ": "Mémoire", "avant": "8 Go", "apres": "16 Go"}])
        self.assertEqual((c.logiciels_ajoutes, c.logiciels_retires), (["VLC 3.0"], ["7-Zip 23"]))
        self.assertEqual(c.logiciels_maj, [{"nom": "Firefox", "avant": "120", "apres": "121"}])
        self.assertIsNone(c.vu_le)
        # la fiche reprend la nouvelle mémoire, et affiche l'alerte et le détail
        self.e.refresh_from_db()
        self.assertEqual(self.e.caracteristiques["RAM"], "16 Go")
        r = self.client.get(f"/equipements/{self.e.pk}/")
        self.assertContains(r, "Configuration modifiée")
        self.assertContains(r, "VLC 3.0")
        # la liste : icône, widget, filtre
        r = self.client.get("/equipements/")
        self.assertContains(r, "Configuration matérielle ou logicielle modifiée")
        self.assertEqual(r.context["recap"]["n_config"], 1)
        self.assertEqual(len(self.client.get("/equipements/?alerte=config").context["page_obj"]), 1)
        # marquer comme vu
        self.client.post(f"/equipements/{self.e.pk}/changements-vus/")
        c.refresh_from_db()
        self.assertIsNotNone(c.vu_le)
        self.assertEqual(self.client.get("/equipements/").context["recap"]["n_config"], 0)

    def test_simple_mise_a_jour_de_version_sans_alerte(self):
        self.rapport(inventaire())
        self.rapport(inventaire(logiciels=(("Firefox", "121"), ("7-Zip", "23"))))
        c = ChangementConfiguration.objects.get()
        self.assertIsNotNone(c.vu_le)  # gardée dans l'historique, sans alerte

    def test_actualiser_depuis_la_fiche(self):
        self.rapport(inventaire())
        r = self.client.get(f"/equipements/{self.e.pk}/")
        self.assertContains(r, "Actualiser")
        self.client.post(f"/equipements/{self.e.pk}/actualiser/")
        t = Tache.objects.get(agent=self.agent, type=Tache.Type.INVENTAIRE)
        self.assertContains(self.client.get(f"/equipements/{self.e.pk}/"), "Actualisation demandée")
        etat = self.client.get(f"/equipements/{self.e.pk}/actualisation/").json()
        self.assertTrue(etat["en_cours"])
        # le poste reçoit la demande puis renvoie son inventaire
        rep = self.rapport(inventaire(ram=16))
        self.assertTrue(rep["inventaire_requis"] or any(x["type"] == "INVENTAIRE" for x in rep["taches"]))
        self.client.post(f"/api/postes/taches/{t.pk}/resultat/", json.dumps({"reussie": True, "code_retour": 0}),
                         content_type="application/json", HTTP_AUTHORIZATION=f"Agent {self.jeton}")
        self.assertFalse(self.client.get(f"/equipements/{self.e.pk}/actualisation/").json()["en_cours"])

    def test_pret_en_retard(self):
        from operations.services import affecter_rapidement
        u = Utilisateur.objects.create_user("agent1", password="x" * 12, first_name="Ali", last_name="B")
        u.entite = self.dg
        u.save()
        from operations.models import Affectation
        affecter_rapidement(self.e, u, self.admin, "PROVISOIRE", timezone.localdate() + timedelta(days=3))
        Affectation.objects.update(date_debut=timezone.localdate() - timedelta(days=10),
                                   date_retour_prevue=timezone.localdate() - timedelta(days=2))
        r = self.client.get(f"/equipements/{self.e.pk}/")
        self.assertContains(r, "Retour en retard de 2 j")
        r = self.client.get("/equipements/")
        self.assertEqual(r.context["recap"]["n_retard"], 1)
        self.assertContains(r, "Prêt non rendu à la date prévue")
        self.assertEqual(len(self.client.get("/equipements/?alerte=retard").context["page_obj"]), 1)

    def test_date_de_retour_obligatoire_pour_un_pret(self):
        u = Utilisateur.objects.create_user("agent2", password="x" * 12)
        u.entite = self.dg
        u.save()
        r = self.client.get(f"/equipements/{self.e.pk}/")
        self.assertContains(r, 'name="date_retour"')
        self.client.post(f"/equipements/{self.e.pk}/affecter/", {"beneficiaire": "agent2", "type": "PROVISOIRE"})
        from operations.models import Affectation
        self.assertFalse(Affectation.objects.exists())
