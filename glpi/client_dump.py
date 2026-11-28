"""Lecture d'une sauvegarde SQL de GLPI (export phpMyAdmin ou mysqldump), sans serveur MySQL.

Même interface que ClientGlpi / ClientGlpiSql : `with client: client.lister("Computer")`.
Seules les instructions INSERT des tables demandées sont analysées ; rien n'est exécuté.
"""
import re
from decimal import Decimal

from .client import ErreurGlpi
from .client_sql import table

INSERT = re.compile(r"INSERT INTO `(?P<table>\w+)`\s*(?:\((?P<colonnes>[^)]*)\))?\s*VALUES\s*", re.I)
ECHAPPEMENTS = {"0": "\0", "b": "\b", "n": "\n", "r": "\r", "t": "\t", "Z": "\x1a"}


def _valeurs(texte, pos):
    """Analyse « (…),(…); » à partir de `pos`. Renvoie (liste de tuples, position après le « ; »)."""
    lignes, n = [], len(texte)
    while pos < n:
        while pos < n and texte[pos] in " \t\r\n,":
            pos += 1
        if pos >= n:
            break
        if texte[pos] == ";":
            return lignes, pos + 1
        if texte[pos] != "(":
            raise ErreurGlpi(f"Sauvegarde SQL illisible près de : {texte[pos:pos + 60]!r}")
        pos += 1
        ligne = []
        while True:
            while texte[pos] in " \t\r\n":
                pos += 1
            c = texte[pos]
            if c == "'":
                pos += 1
                morceaux, debut = [], pos
                while True:
                    c = texte[pos]
                    if c == "\\":
                        morceaux.append(texte[debut:pos])
                        suivant = texte[pos + 1]
                        morceaux.append(ECHAPPEMENTS.get(suivant, suivant))
                        pos += 2
                        debut = pos
                    elif c == "'":
                        if pos + 1 < n and texte[pos + 1] == "'":  # '' = apostrophe
                            morceaux.append(texte[debut:pos + 1])
                            pos += 2
                            debut = pos
                        else:
                            morceaux.append(texte[debut:pos])
                            pos += 1
                            break
                    else:
                        pos += 1
                ligne.append("".join(morceaux))
            else:
                fin = pos
                while texte[fin] not in ",)":
                    fin += 1
                brut = texte[pos:fin].strip()
                pos = fin
                if brut.upper() == "NULL":
                    ligne.append(None)
                elif re.fullmatch(r"-?\d+", brut):
                    ligne.append(int(brut))
                elif re.fullmatch(r"-?\d*\.\d+(e-?\d+)?", brut, re.I):
                    ligne.append(Decimal(brut))
                else:
                    ligne.append(brut)
            while texte[pos] in " \t\r\n":
                pos += 1
            if texte[pos] == ",":
                pos += 1
                continue
            if texte[pos] == ")":
                pos += 1
                break
        lignes.append(ligne)
    return lignes, pos


class ClientGlpiDump:
    def __init__(self, chemin=None, contenu=None, prefixe="glpi_"):
        if not chemin and contenu is None:
            raise ErreurGlpi("Aucune sauvegarde SQL de GLPI fournie.")
        self.chemin, self.contenu, self.prefixe = chemin, contenu, prefixe or "glpi_"
        self.texte, self.index = None, {}

    def ouvrir(self):
        if self.texte is None:
            if self.contenu is not None:
                brut = self.contenu
            else:
                try:
                    with open(self.chemin, "rb") as f:
                        brut = f.read()
                except OSError as e:
                    raise ErreurGlpi(f"Sauvegarde SQL introuvable : {e}") from e
            self.texte = brut.decode("utf-8", "replace") if isinstance(brut, bytes) else brut
            for m in INSERT.finditer(self.texte):
                self.index.setdefault(m.group("table"), []).append(m)
            if not self.index:
                raise ErreurGlpi("Aucune donnée (INSERT INTO) trouvée : ce fichier n'est pas une sauvegarde SQL de GLPI.")
        return self

    def fermer(self):
        pass

    def __enter__(self):
        return self.ouvrir()

    def __exit__(self, *exc):
        self.fermer()

    def _lignes(self, nom):
        for m in self.index.get(nom, []):
            if not m.group("colonnes"):
                raise ErreurGlpi(f"La sauvegarde ne nomme pas les colonnes de {nom} (exporter avec « noms de colonnes »).")
            colonnes = [c.strip().strip("`") for c in m.group("colonnes").split(",")]
            lignes, _ = _valeurs(self.texte, m.end())
            for l in lignes:
                yield dict(zip(colonnes, l))

    def profil(self):
        version = next((l["value"] for l in self._lignes(self.prefixe + "configs")
                        if l.get("context") == "core" and l.get("name") == "version"), None)
        return {"login": "sauvegarde SQL", "version": version}

    def tables(self):
        return {t: sum(1 for _ in self._lignes(t)) for t in self.index}

    def lister(self, itemtype):
        nom = self.prefixe + table(itemtype)[len("glpi_"):]
        for ligne in self._lignes(nom):
            if ligne.get("is_template") or ligne.get("is_deleted"):
                continue
            yield ligne
