import io
import tarfile
import zipfile
from datetime import date

from django.test import TestCase, override_settings

from comptes.models import Role, Utilisateur, UtilisateurRole
from core.models import Entite, Localisation
from inventaire.models import Equipement, Licence
from operations.models import Affectation
from .importeur import Importeur, ajouter_mois, executer_import, statut_depuis_etat
from .models import ImportGlpi, LienGlpi

DONNEES = {
    "Entity": [{"id": 0, "name": "Root entity", "entities_id": -1, "level": 1},
               {"id": 3, "name": "DR Est", "entities_id": 0, "level": 2},
               {"id": 7, "name": "Agence Sétif", "entities_id": 3, "level": 3}],
    "Location": [{"id": 1, "name": "Bureau 12", "completename": "Siège > Bureau 12", "entities_id": 3, "building": "A"}],
    "Supplier": [{"id": 1, "name": "Info Services"}],
    "Manufacturer": [{"id": 1, "name": "Dell"}, {"id": 2, "name": "Microsoft"}],
    "UserEmail": [{"id": 1, "users_id": 5, "email": "k.amrani@exemple.dz", "is_default": 1}],
    "User": [{"id": 2, "name": "glpi"}, {"id": 5, "name": "k.amrani", "firstname": "Karim", "realname": "Amrani",
                                         "entities_id": 3, "is_active": 1}],
    "State": [{"id": 1, "name": "En service"}, {"id": 2, "name": "En stock"}, {"id": 3, "name": "Réformé"}],
    "ComputerType": [{"id": 1, "name": "Portable"}, {"id": 2, "name": "Serveur"}],
    "ComputerModel": [{"id": 1, "name": "Latitude 5540"}],
    "Computer": [
        {"id": 10, "name": "PC-SET-01", "serial": "ABC123", "otherserial": "INV-0001", "entities_id": 7,
         "locations_id": 1, "manufacturers_id": 1, "computermodels_id": 1, "computertypes_id": 1, "states_id": 1,
         "users_id": 5, "comment": "Poste du chef d'agence"},
        {"id": 11, "name": "SRV-01", "serial": "S999", "entities_id": 3, "computertypes_id": 2, "states_id": 2},
        {"id": 12, "name": "VIEUX", "serial": "OLD", "entities_id": 3, "states_id": 3},
        {"id": 13, "name": "GABARIT", "is_template": 1},
    ],
    "Infocom": [{"id": 1, "itemtype": "Computer", "items_id": 10, "buy_date": "2024-03-15", "warranty_duration": 36,
                 "value": "185000.00", "suppliers_id": 1}],
    "Monitor": [{"id": 20, "name": "Écran 24", "serial": "MON1", "entities_id": 7, "states_id": 1}],
    "Software": [{"id": 1, "name": "Office 2021", "manufacturers_id": 2}],
    "SoftwareLicense": [{"id": 1, "softwares_id": 1, "name": "Office – lot Est", "serial": "XXXX-YYYY", "number": 25,
                         "expire": "2027-06-30", "entities_id": 3}],
}


class FauxGlpi:
    """Remplace l'API GLPI : mêmes méthodes que ClientGlpi, données en mémoire."""
    def __init__(self, donnees=None, erreur=None):
        self.donnees, self.erreur = donnees or DONNEES, erreur

    def __enter__(self):
        if self.erreur:
            from .client import ErreurGlpi
            raise ErreurGlpi(self.erreur)
        return self

    def __exit__(self, *exc):
        pass

    def lister(self, itemtype):
        return [i for i in self.donnees.get(itemtype, []) if not i.get("is_template")]


class ImportTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="DG", nom="Direction Générale", type=Entite.Type.DG)

    def importer(self, **options):
        return Importeur(FauxGlpi(), options).executer()

    def test_import_complet(self):
        c = self.importer()
        est = Entite.objects.get(nom="DR Est")
        setif = Entite.objects.get(nom="Agence Sétif")
        self.assertEqual((est.parent, est.type, setif.parent, setif.type), (self.dg, "DR", est, "UNITE"))
        self.assertTrue(Localisation.objects.filter(libelle="Siège > Bureau 12", entite=est, batiment="A").exists())
        u = Utilisateur.objects.get(username="k.amrani")
        self.assertEqual((u.first_name, u.email, u.entite), ("Karim", "k.amrani@exemple.dz", est))
        self.assertFalse(u.has_usable_password())
        self.assertFalse(Utilisateur.objects.filter(username="glpi").exists())

        pc = Equipement.objects.get(numero_serie="ABC123")
        self.assertEqual(pc.code_inventaire, "INV-0001")
        self.assertEqual((pc.hostname, pc.entite, pc.statut, str(pc.modele)), ("PC-SET-01", setif, "AFFECTE", "Dell Latitude 5540"))
        self.assertEqual((pc.date_acquisition, pc.fin_garantie, pc.valeur_acquisition), (date(2024, 3, 15), date(2027, 3, 15), 185000))
        self.assertEqual(pc.fournisseur.nom, "Info Services")
        self.assertEqual(pc.localisation.libelle, "Siège > Bureau 12")
        self.assertEqual(pc.affectation_active.lignes_beneficiaires.get().utilisateur, u)
        srv = Equipement.objects.get(numero_serie="S999")
        self.assertEqual((srv.categorie.famille, srv.statut), ("SERVEUR", "EN_STOCK"))
        self.assertEqual(Equipement.objects.get(numero_serie="OLD").statut, "REFORME")
        self.assertFalse(Equipement.objects.filter(hostname="GABARIT").exists())
        self.assertEqual(Equipement.objects.get(numero_serie="MON1").categorie.famille, "ECRAN")

        lic = Licence.objects.get()
        self.assertEqual((str(lic.logiciel), lic.cle, lic.nb_postes, lic.entite), ("Office 2021 (Microsoft)", "XXXX-YYYY", 25, est))
        self.assertEqual(c["matériel (ordinateur)"]["créés"], 3)

    def test_relance_sans_doublon_et_sans_ecraser(self):
        self.importer()
        pc = Equipement.objects.get(numero_serie="ABC123")
        pc.statut = Equipement.Statut.EN_REPARATION
        pc.save()
        nb = (Equipement.objects.count(), Entite.objects.count(), Affectation.objects.count(), Licence.objects.count())
        c = self.importer()
        self.assertEqual(nb, (Equipement.objects.count(), Entite.objects.count(), Affectation.objects.count(),
                              Licence.objects.count()))
        pc.refresh_from_db()
        self.assertEqual(pc.statut, "EN_REPARATION")  # statut modifié dans ParcMaster conservé
        self.assertEqual(c["matériel (ordinateur)"]["mis à jour"], 3)

    def test_utilisateur_existant_complete(self):
        u = Utilisateur.objects.create_user("K.Amrani", password="x" * 12, first_name="")
        self.importer()
        u.refresh_from_db()
        self.assertEqual(u.first_name, "Karim")
        self.assertEqual(Utilisateur.objects.filter(username__iexact="k.amrani").count(), 1)

    def test_options(self):
        self.importer(utilisateurs=False, licences=False, materiels=["Monitor"], affectations=False)
        self.assertEqual(Equipement.objects.count(), 1)
        self.assertFalse(Licence.objects.exists())

    def test_simulation_n_ecrit_rien(self):
        job = ImportGlpi.objects.create(simulation=True, options={})
        job = executer_import(job, client=FauxGlpi())
        self.assertEqual(job.statut, "TERMINE")
        self.assertFalse(Equipement.objects.exists())
        self.assertFalse(LienGlpi.objects.exists())
        self.assertEqual(job.compteurs["matériel (ordinateur)"]["créés"], 3)
        self.assertIn("Simulation terminée", job.journal)

    def test_echec_consigne(self):
        job = executer_import(ImportGlpi.objects.create(), client=FauxGlpi(erreur="GLPI a répondu 401"))
        self.assertEqual(job.statut, "ECHEC")
        self.assertIn("401", job.journal)

    def test_outils(self):
        self.assertEqual(ajouter_mois(date(2024, 1, 31), 1), date(2024, 2, 29))
        self.assertEqual(statut_depuis_etat("Hors service", True), "EN_PANNE")
        self.assertEqual(statut_depuis_etat("", False), "EN_STOCK")


@override_settings(GLPI_IMPORT_SYNCHRONE=True)
class PagesTests(TestCase):
    def setUp(self):
        self.admin = Utilisateur.objects.create_superuser("admin", "a@exemple.dz", "x" * 12)
        Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)

    def test_page_reservee_aux_super_admins(self):
        tech = Utilisateur.objects.create_user("tech", password="x" * 12)
        UtilisateurRole.objects.create(utilisateur=tech, role=Role.TECHNICIEN)
        self.client.force_login(tech)
        self.assertEqual(self.client.get("/import-glpi/").status_code, 403)

    def test_parametres_et_lancement(self):
        from unittest import mock
        self.client.force_login(self.admin)
        self.assertEqual(self.client.get("/import-glpi/").status_code, 200)
        with mock.patch("glpi.importeur.client_configure", return_value=FauxGlpi()):
            r = self.client.post("/import-glpi/", {"action": "importer", "source": "api", "url": "https://glpi.test", "user_token": "abc",
                                                   "app_token": "def", "organisation": "on", "materiel_Computer": "on"})
        job = ImportGlpi.objects.get()
        self.assertRedirects(r, f"/import-glpi/{job.pk}/")
        self.assertEqual(job.statut, "TERMINE", job.journal)
        self.assertEqual(Equipement.objects.count(), 3)
        from core.models import Parametre
        self.assertEqual(Parametre.get("GLPI_USER_TOKEN"), "abc")
        # jetons vides au second envoi : les anciens sont conservés
        self.client.post("/import-glpi/", {"action": "enregistrer", "source": "api", "url": "https://glpi.test"})
        self.assertEqual(Parametre.get("GLPI_USER_TOKEN"), "abc")
        self.assertContains(self.client.get(f"/import-glpi/{job.pk}/"), "Ordinateur".lower())


@override_settings(POSTES_CA_CERT="")
class AgentTelechargementTests(TestCase):
    def setUp(self):
        self.admin = Utilisateur.objects.create_superuser("admin", "a@exemple.dz", "x" * 12)
        self.client.force_login(self.admin)

    def test_generation_cle_et_paquets(self):
        r = self.client.get("/postes/installer-agent/")
        self.assertContains(r, "Aucune clé d'enregistrement")
        self.assertEqual(self.client.get("/postes/installer-agent/windows.zip").status_code, 302)  # pas de clé
        self.client.post("/postes/installer-agent/cle/")
        from core.models import Parametre
        cle = Parametre.get("POSTES_CLE_ENROLEMENT")
        self.assertTrue(len(cle) > 20)

        r = self.client.get("/postes/installer-agent/windows.zip?serveur=https://parc.test:8443&entite=DR-EST")
        z = zipfile.ZipFile(io.BytesIO(r.content))
        noms = z.namelist()
        self.assertIn("ParcMaster-Agent-Windows/ParcInfoAgent.ps1", noms)
        cmd = z.read("ParcMaster-Agent-Windows/installer.cmd").decode()
        self.assertIn(cle, cmd)
        self.assertIn("-Serveur 'https://parc.test:8443'", cmd)
        self.assertIn("-Entite 'DR-EST'", cmd)

        r = self.client.get("/postes/installer-agent/linux.tar.gz?serveur=https://parc.test:8443")
        t = tarfile.open(fileobj=io.BytesIO(r.content))
        lanceur = t.extractfile("parcmaster-agent-linux/installer-parcmaster.sh").read().decode()
        self.assertIn(f"--cle '{cle}'", lanceur)

    def test_technicien_ne_telecharge_pas_la_cle(self):
        tech = Utilisateur.objects.create_user("tech", password="x" * 12)
        UtilisateurRole.objects.create(utilisateur=tech, role=Role.TECHNICIEN)
        self.client.force_login(tech)
        self.assertContains(self.client.get("/postes/installer-agent/"), "réservé aux administrateurs")
        self.assertEqual(self.client.get("/postes/installer-agent/windows.zip").status_code, 403)


class FauxCurseur:
    def __init__(self, tables, journal):
        self.tables, self.journal, self.lignes = tables, journal, []

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        pass

    def execute(self, sql):
        self.journal.append(sql)
        import re as _re
        m = _re.search(r"FROM `(\w+)`", sql)
        if m:
            if m.group(1) not in self.tables:
                import pymysql
                raise pymysql.err.ProgrammingError(1146, f"Table '{m.group(1)}' doesn't exist")
            self.lignes = list(self.tables[m.group(1)])

    def fetchone(self):
        return self.lignes[0] if self.lignes else None

    def __iter__(self):
        return iter(self.lignes)


class FausseConnexion:
    def __init__(self, tables):
        self.tables, self.journal, self.fermee = tables, [], False

    def cursor(self):
        return FauxCurseur(self.tables, self.journal)

    def close(self):
        self.fermee = True


class ClientSqlTests(TestCase):
    TABLES = {
        "glpi_configs": [{"value": "10.0.16"}],
        "glpi_entities": [{"id": 0, "name": "Racine", "entities_id": None, "level": 1}],
        "glpi_computers": [{"id": 1, "name": "PC1", "is_deleted": 0, "is_template": 0},
                           {"id": 2, "name": "SUPPRIME", "is_deleted": 1, "is_template": 0},
                           {"id": 3, "name": "MODELE", "is_deleted": 0, "is_template": 1}],
    }

    def connecter(self):
        from unittest import mock
        from .client_sql import ClientGlpiSql
        cnx = FausseConnexion(self.TABLES)
        c = ClientGlpiSql("10.0.0.5", "glpi", "lecteur", "secret")
        with mock.patch("pymysql.connect", return_value=cnx) as connect:
            c.ouvrir()
        return c, cnx, connect

    def test_noms_de_tables(self):
        from .client_sql import table
        self.assertEqual(table("Entity"), "glpi_entities")
        self.assertEqual(table("NetworkEquipmentModel"), "glpi_networkequipmentmodels")
        self.assertEqual(table("SoftwareLicense"), "glpi_softwarelicenses")
        self.assertEqual(table("UserEmail"), "glpi_useremails")

    def test_lecture_seule_et_filtrage(self):
        c, cnx, connect = self.connecter()
        self.assertEqual(connect.call_args.kwargs["database"], "glpi")
        self.assertIn("SET SESSION TRANSACTION READ ONLY", cnx.journal)
        self.assertEqual([x["name"] for x in c.lister("Computer")], ["PC1"])
        self.assertEqual(c.profil()["version"], "10.0.16")
        with self.assertRaisesMessage(Exception, "glpi_phones"):
            list(c.lister("Phone"))
        c.fermer()
        self.assertTrue(cnx.fermee)

    def test_import_depuis_la_base(self):
        """L'importeur fonctionne avec la source MySQL (mêmes noms de champs que l'API)."""
        from unittest import mock
        from core.models import Parametre
        Entite.objects.create(code="DG", nom="DG", type=Entite.Type.DG)
        for cle, val in {"GLPI_SOURCE": "mysql", "GLPI_DB_HOTE": "10.0.0.5", "GLPI_DB_UTILISATEUR": "lecteur",
                         "GLPI_DB_MOT_DE_PASSE": "secret"}.items():
            Parametre.objects.create(cle=cle, valeur=val)
        tables = {f"glpi_{k.lower()}s" if k != "Entity" else "glpi_entities": v for k, v in DONNEES.items()}
        with mock.patch("pymysql.connect", return_value=FausseConnexion(tables)):
            job = executer_import(ImportGlpi.objects.create(options={"materiels": ["Computer"]}))
        self.assertEqual(job.statut, "TERMINE", job.journal)
        self.assertIn("Connexion à la base GLPI ouverte", job.journal)
        self.assertEqual(Equipement.objects.count(), 3)


DUMP = r"""-- phpMyAdmin SQL Dump
CREATE TABLE IF NOT EXISTS `glpi_computers` (`id` int);
INSERT INTO `glpi_computers` (`id`, `entities_id`, `name`, `serial`, `otherserial`, `contact`, `states_id`, `is_deleted`, `is_template`, `comment`) VALUES
(1, 2, 'PC-01', 'SN1', 'INV-1', 'Ali Ben', 5, 0, 0, 'Poste d\'accueil\nbureau ''3'''),
(2, 2, 'PC-02', NULL, '', '', 1, 0, 0, NULL),
(3, 2, 'SUPPR', NULL, NULL, NULL, 0, 1, 0, NULL);
INSERT INTO `glpi_infocoms` (`id`, `items_id`, `itemtype`, `value`, `buy_date`, `warranty_duration`) VALUES
(1, 1, 'Computer', '120000.0000', '2023-05-02', 24), (2, 2, 'Computer', 0.5000, NULL, 0);
INSERT INTO `glpi_configs` (`id`, `context`, `name`, `value`) VALUES (1, 'core', 'version', '10.0.2');
"""


class DumpTests(TestCase):
    def test_lecture_du_dump(self):
        from decimal import Decimal
        from .client_dump import ClientGlpiDump
        with ClientGlpiDump(contenu=DUMP.encode()) as c:
            pcs = list(c.lister("Computer"))
            self.assertEqual([p["name"] for p in pcs], ["PC-01", "PC-02"])  # supprimé exclu
            self.assertEqual(pcs[0]["comment"], "Poste d'accueil\nbureau '3'")
            self.assertIsNone(pcs[1]["serial"])
            inf = list(c.lister("Infocom"))
            self.assertEqual((inf[0]["value"], inf[1]["value"]), ("120000.0000", Decimal("0.5000")))
            self.assertEqual(c.profil()["version"], "10.0.2")
            self.assertEqual(list(c.lister("Monitor")), [])

    def test_fichier_qui_n_est_pas_un_dump(self):
        from .client import ErreurGlpi
        from .client_dump import ClientGlpiDump
        with self.assertRaises(ErreurGlpi):
            ClientGlpiDump(contenu=b"bonjour").ouvrir()


class RapprochementTests(TestCase):
    def setUp(self):
        self.dg = Entite.objects.create(code="LNHC", nom="LNHC", type="DG")
        self.drc = Entite.objects.create(code="DR-CENTRE", nom="Direction Régionale Centre", type="DR", parent=self.dg)
        self.dro = Entite.objects.create(code="DR-OUEST", nom="Direction Régionale Ouest", type="DR", parent=self.dg)
        self.reghaia = Entite.objects.create(code="U-REGHAIA", nom="Unité Réghaia", type="UNITE", parent=self.drc)
        self.sba = Entite.objects.create(code="U-SBA", nom="Unité Sidi Belabbas", type="UNITE", parent=self.dro)
        self.medea = Entite.objects.create(code="A-MEDEA", nom="Antenne Médéa", type="ANTENNE", parent=self.reghaia)

    def test_regles(self):
        from .importeur import Rapprochement
        r = Rapprochement({"Unité Hammadi": "U-REGHAIA"})
        self.assertEqual(r.trouver("DRC", self.dg)[0], self.drc)                       # sigle
        self.assertEqual(r.trouver("Unité SIDI Bel Abbes", self.dro)[0], self.sba)     # orthographe proche
        self.assertEqual(r.trouver("Antenne Médéa", self.dro)[0], self.medea)          # même nom, autre DR
        self.assertEqual(r.trouver("Unité Hammadi", self.drc)[0], self.reghaia)        # correspondance imposée
        self.assertIsNone(Rapprochement().trouver("Unité Hammadi", self.drc)[0])       # sinon : aucune

    def test_import_rattache_sans_creer(self):
        donnees = {**DONNEES, "Entity": [{"id": 0, "name": "Direction Générale", "entities_id": None, "level": 1},
                                         {"id": 5, "name": "DRC", "entities_id": 0, "level": 2},
                                         {"id": 6, "name": "Unité Hammadi", "entities_id": 5, "level": 3}],
                   "Computer": [{"id": 1, "name": "PC1", "entities_id": 6, "states_id": 0, "contact": "Ali"},
                                {"id": 2, "name": "PC2", "entities_id": 5, "states_id": 0}]}
        nb = Entite.objects.count()
        Importeur(FauxGlpi(donnees), {"materiels": ["Computer"], "utilisateurs": False, "licences": False}).executer()
        self.assertEqual(Entite.objects.count(), nb)
        pc1 = Equipement.objects.get(hostname="PC1")
        self.assertEqual((pc1.entite, pc1.statut, pc1.caracteristiques["Utilisateur (GLPI)"]), (self.drc, "AFFECTE", "Ali"))
        self.assertEqual(Equipement.objects.get(hostname="PC2").statut, "EN_STOCK")
        # relance avec une correspondance : le matériel suit
        Importeur(FauxGlpi(donnees), {"materiels": ["Computer"], "utilisateurs": False, "licences": False,
                                      "correspondances": {"Unité Hammadi": "U-REGHAIA"}}).executer()
        pc1.refresh_from_db()
        self.assertEqual(pc1.entite, self.reghaia)


class CorrespondancesTypesTests(TestCase):
    def test_categories_et_etats(self):
        from .importeur import etat_physique
        dg = Entite.objects.create(code="DG", nom="DG", type="DG")
        donnees = {"Entity": [{"id": 0, "name": "R", "entities_id": None}], "ComputerType": [
            {"id": 2, "name": "Ordinateur de bureau"}, {"id": 10, "name": "DESKTOP"}, {"id": 11, "name": "LAPTOP"}],
            "MonitorType": [{"id": 1, "name": "ecran"}], "NetworkEquipmentType": [{"id": 1, "name": "Serveur"}],
            "Computer": [{"id": 1, "computertypes_id": 2}, {"id": 2, "computertypes_id": 10}, {"id": 3, "computertypes_id": 11}],
            "Monitor": [{"id": 1, "monitortypes_id": 1}, {"id": 2}], "NetworkEquipment": [{"id": 1, "networkequipmenttypes_id": 1}]}
        Importeur(FauxGlpi(donnees), {"utilisateurs": False, "licences": False,
                                      "materiels": ["Computer", "Monitor", "NetworkEquipment"]}).executer()
        cats = {e.categorie.libelle for e in Equipement.objects.all()}
        self.assertEqual(cats, {"Ordinateur de bureau", "Ordinateur portable", "Écran", "Serveur"})
        self.assertEqual(Equipement.objects.filter(categorie__famille="SERVEUR").count(), 1)
        self.assertEqual([etat_physique(x) for x in ("Neuf", "Bon état", "Moyen", "MAUVAIS", "En Panne", "Introuvable")],
                         ["NEUF", "BON", "USAGE", "HS", "HS", None])
        self.assertTrue(dg)
