"""Lecture directe de la base MySQL / MariaDB de GLPI (9.5 / 10.x), en lecture seule.

Même interface que ClientGlpi (API REST) : `with client: client.lister("Computer")`.
Les colonnes des tables GLPI portent les mêmes noms que les champs de l'API, l'importeur est donc commun.
Un compte MySQL limité à SELECT suffit, ex. :
    CREATE USER 'parcmaster'@'192.168.8.41' IDENTIFIED BY '…';
    GRANT SELECT ON glpi.* TO 'parcmaster'@'192.168.8.41';
"""
import re

from .client import ErreurGlpi

# Tables dont le nom ne suit pas la règle glpi_<itemtype en minuscules>s
TABLES = {"Entity": "glpi_entities", "DeviceMemory": "glpi_devicememories",
          "Item_DeviceProcessor": "glpi_items_deviceprocessors", "Item_DeviceMemory": "glpi_items_devicememories",
          "Item_DeviceHardDrive": "glpi_items_deviceharddrives", "Item_DeviceGraphicCard": "glpi_items_devicegraphiccards",
          "Item_OperatingSystem": "glpi_items_operatingsystems"}


def table(itemtype):
    if itemtype in TABLES:
        return TABLES[itemtype]
    if not re.fullmatch(r"[A-Za-z]+", itemtype):
        raise ErreurGlpi(f"Type GLPI invalide : {itemtype}")
    return TABLES.get(itemtype, f"glpi_{itemtype.lower()}s")


class ClientGlpiSql:
    def __init__(self, hote, base, utilisateur, mot_de_passe, port=3306, prefixe="glpi_", timeout=20):
        if not hote or not base or not utilisateur:
            raise ErreurGlpi("Serveur, base et utilisateur MySQL de GLPI sont obligatoires.")
        self.params = {"host": hote.strip(), "port": int(port or 3306), "user": utilisateur.strip(),
                       "password": mot_de_passe or "", "database": base.strip(), "charset": "utf8mb4",
                       "connect_timeout": timeout, "read_timeout": 300}
        self.prefixe = prefixe or "glpi_"
        self.cnx = None

    def ouvrir(self):
        import pymysql
        import pymysql.cursors
        try:
            self.cnx = pymysql.connect(cursorclass=pymysql.cursors.DictCursor, **self.params)
            with self.cnx.cursor() as c:  # lecture seule : aucune écriture possible par cette session
                c.execute("SET SESSION TRANSACTION READ ONLY")
        except pymysql.err.OperationalError as e:
            raise ErreurGlpi(f"Connexion MySQL à GLPI impossible ({self.params['host']}:{self.params['port']}) : "
                             f"{e.args[-1] if e.args else e}") from e
        return self

    def fermer(self):
        if self.cnx:
            try:
                self.cnx.close()
            finally:
                self.cnx = None

    def __enter__(self):
        return self.ouvrir()

    def __exit__(self, *exc):
        self.fermer()

    def _table(self, itemtype):
        return self.prefixe + table(itemtype)[len("glpi_"):]

    def profil(self):
        version = None
        with self.cnx.cursor() as c:
            try:
                c.execute(f"SELECT value FROM `{self.prefixe}configs` WHERE context='core' AND name='version'")
                ligne = c.fetchone()
                version = ligne["value"] if ligne else None
            except Exception:  # noqa: BLE001 – table absente : version inconnue
                pass
        return {"login": self.params["user"], "version": version}

    def lister(self, itemtype):
        """Toutes les lignes de la table ; objets supprimés (corbeille) et gabarits exclus."""
        import pymysql
        nom = self._table(itemtype)
        with self.cnx.cursor() as c:
            try:
                c.execute(f"SELECT * FROM `{nom}`")
            except pymysql.err.ProgrammingError as e:
                raise ErreurGlpi(f"Table {nom} introuvable ou non autorisée : {e.args[-1] if e.args else e}") from e
            for ligne in c:
                if ligne.get("is_template") or ligne.get("is_deleted"):
                    continue
                yield ligne
