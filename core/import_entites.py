"""Import de l'arborescence des entités depuis un export Excel (ex. Odoo « Unité opérationnelle »).

Colonnes reconnues (l'ordre et la casse sont libres, accents facultatifs) :
  Code | Nom | Parent DG | Parent DR | Parent Unité | DG? | DR? | Unité?
Les colonnes « Parent … » contiennent « [code] Nom ». Type : DG?, DR?, Unité? ; aucune case → Antenne.
Parent : le plus proche renseigné (Unité, puis DR, puis DG) qui n'est pas l'entité elle-même.
Les entités sont reconnues par leur référence externe (le code du fichier) : un réimport met à jour sans doublon.
"""
import re
import unicodedata

from django.db import transaction
from django.utils.text import slugify

from .models import Entite

T = Entite.Type
COLONNES = {"code": ["code", "id", "reference"], "nom": ["nom", "name", "libelle", "designation"],
            "parent_dg": ["parent dg"], "parent_dr": ["parent dr"], "parent_unite": ["parent unite"],
            "dg": ["dg?", "dg", "est dg"], "dr": ["dr?", "dr", "est dr"], "unite": ["unite?", "unite", "est unite"]}
PREFIXES = {T.DG: "", T.DR: "DR-", T.UNITE: "U-", T.ANTENNE: "A-"}
MOTS_INUTILES = r"^(direction regionale|direction generale|unite|antenne)\s+"


class ErreurImport(Exception):
    pass


class Arret(Exception):
    pass


def _norm(v):
    v = unicodedata.normalize("NFKD", str(v or "")).encode("ascii", "ignore").decode().lower().strip()
    return re.sub(r"\s+", " ", v)


def _vrai(v):
    return v is True or _norm(v) in ("1", "true", "vrai", "oui", "yes", "x")


def _ref(v):
    """« [29] Unité Réghaia » → « 29 »."""
    m = re.match(r"\s*\[([^\]]+)\]", str(v or ""))
    return m.group(1).strip() if m else ""


def lire_classeur(fichier):
    import openpyxl
    try:
        wb = openpyxl.load_workbook(fichier, read_only=True, data_only=True)
    except Exception as e:  # noqa: BLE001 – fichier illisible
        raise ErreurImport(f"Fichier Excel illisible : {e}") from e
    lignes = list(wb.active.iter_rows(values_only=True))
    if not lignes:
        raise ErreurImport("Le fichier est vide.")
    entete = [_norm(c) for c in lignes[0]]
    index = {}
    for cle, noms in COLONNES.items():
        for i, c in enumerate(entete):
            if c in noms:
                index[cle] = i
                break
    manquantes = [c for c in ("code", "nom") if c not in index]
    if manquantes:
        raise ErreurImport(f"Colonnes introuvables : {', '.join(manquantes)} (en-tête lu : {lignes[0]}).")
    res = []
    for n, l in enumerate(lignes[1:], start=2):
        val = lambda cle: l[index[cle]] if cle in index and index[cle] < len(l) else None  # noqa: E731
        code = str(val("code") or "").strip()
        nom = str(val("nom") or "").strip()
        if not code and not nom:
            continue
        if not code or not nom:
            raise ErreurImport(f"Ligne {n} : code ou nom manquant.")
        type_ = T.DG if _vrai(val("dg")) else T.DR if _vrai(val("dr")) else T.UNITE if _vrai(val("unite")) else T.ANTENNE
        parent = ""
        for cle in ("parent_unite", "parent_dr", "parent_dg"):
            r = _ref(val(cle))
            if r and r != code:
                parent = r
                break
        res.append({"ligne": n, "code": code, "nom": nom[:200], "type": type_, "parent": "" if type_ == T.DG else parent})
    return res


def _code_lisible(nom, type_, existants):
    base = re.sub(MOTS_INUTILES, "", _norm(nom))
    code = (PREFIXES[type_] + slugify(base).upper())[:30] or f"ENT-{len(existants)}"
    candidat, i = code, 2
    while candidat in existants:
        suffixe = f"-{i}"
        candidat, i = code[:30 - len(suffixe)] + suffixe, i + 1
    existants.add(candidat)
    return candidat


def importer(fichier, simulation=False):
    """Crée / met à jour les entités. Renvoie un compte rendu (arbre, créées, mises à jour, inchangées)."""
    lignes = lire_classeur(fichier)
    par_code = {l["code"]: l for l in lignes}
    for l in lignes:
        if l["parent"] and l["parent"] not in par_code:
            raise ErreurImport(f"Ligne {l['ligne']} ({l['nom']}) : parent « {l['parent']} » absent du fichier.")
    racines = [l for l in lignes if l["type"] == T.DG]
    if len(racines) != 1:
        raise ErreurImport(f"Le fichier doit contenir exactement une DG (trouvé : {len(racines)}).")

    # Ordre de création : chaque entité après son parent (et détection des boucles)
    profondeur = {}

    def prof(code, vus=()):
        if code in vus:
            raise ErreurImport(f"Boucle dans l'arborescence autour de « {par_code[code]['nom']} ».")
        if code not in profondeur:
            p = par_code[code]["parent"]
            profondeur[code] = 0 if not p else prof(p, vus + (code,)) + 1
        return profondeur[code]
    for l in lignes:
        prof(l["code"])
    lignes.sort(key=lambda l: (profondeur[l["code"]], l["nom"]))

    for l in lignes:
        if l["parent"]:
            tp = par_code[l["parent"]]["type"]
            if tp not in Entite.PARENTS[l["type"]]:
                raise ErreurImport(f"Ligne {l['ligne']} : {l['nom']} ({T(l['type']).label}) ne peut pas dépendre de "
                                   f"{par_code[l['parent']]['nom']} ({T(tp).label}).")

    compte = {"crees": 0, "maj": 0, "inchangees": 0}
    codes = set(Entite.objects.values_list("code", flat=True))
    objets = {}
    try:
        with transaction.atomic():
            for l in lignes:
                e = Entite.objects.filter(ref_externe=l["code"]).first()
                if e is None and l["type"] == T.DG:
                    # la DG existante (s'il n'y en a qu'une) devient la racine du fichier
                    dg = list(Entite.objects.filter(type=T.DG, parent__isnull=True)[:2])
                    e = dg[0] if len(dg) == 1 else None
                parent = objets.get(l["parent"]) if l["parent"] else None
                if e is None:
                    e = Entite.objects.filter(nom__iexact=l["nom"], type=l["type"], ref_externe="").first()
                if e is None:
                    e = Entite(code=_code_lisible(l["nom"], l["type"], codes), nom=l["nom"], type=l["type"],
                               parent=parent, ref_externe=l["code"])
                    e.save()
                    compte["crees"] += 1
                elif (e.nom, e.type, e.parent_id, e.ref_externe, e.actif) != (l["nom"], l["type"], getattr(parent, "pk", None),
                                                                                l["code"], True):
                    e.nom, e.type, e.parent, e.ref_externe, e.actif = l["nom"], l["type"], parent, l["code"], True
                    e.save()
                    compte["maj"] += 1
                else:
                    compte["inchangees"] += 1
                objets[l["code"]] = e
            arbre = _arbre(lignes, objets)
            if simulation:
                raise Arret
    except Arret:
        pass
    return {"compte": compte, "arbre": arbre, "simulation": simulation, "total": len(lignes)}


def _arbre(lignes, objets):
    enfants = {}
    for l in lignes:
        enfants.setdefault(l["parent"], []).append(l)
    res = []

    def parcourir(code_parent, niveau):
        for l in sorted(enfants.get(code_parent, []), key=lambda x: (x["type"] == T.ANTENNE, x["nom"])):
            e = objets[l["code"]]
            res.append({"niveau": niveau, "nom": l["nom"], "type": T(l["type"]).label, "code": e.code, "ref": l["code"],
                        "nb_enfants": len(enfants.get(l["code"], []))})
            parcourir(l["code"], niveau + 1)
    parcourir("", 0)
    return res
