"""Configuration matérielle des ordinateurs (postes fixes, portables, serveurs).

Stockée dans Equipement.caracteristiques sous ces clés, communes à la saisie manuelle, à l'import GLPI
et à l'agent ParcMaster (qui met à jour CPU, RAM, Disque et OS à chaque inventaire).
"""
from .models import Famille

# (clé dans caracteristiques, libellé, aide)
CONFIG_ORDINATEUR = [
    ("CPU", "Processeur", "ex. Intel Core i5-12500 (6 cœurs)"),
    ("RAM", "Mémoire vive", "ex. 16 Go"),
    ("Disque", "Stockage", "ex. 512 Go ou 256 Go + 1 To"),
    ("Type de disque", "Type de stockage", "SSD, HDD, NVMe…"),
    ("OS", "Système d'exploitation", "ex. Windows 11 Pro 23H2"),
    ("Architecture", "Architecture", "64 bits / 32 bits"),
    ("Carte graphique", "Carte graphique", "ex. Intel UHD 770"),
    ("Écran", "Écran intégré", "portables / tout-en-un : ex. 14 pouces"),
]
# « Disques » : liste détaillée [{"taille": "256 Go", "type": "SSD"}, …] ; « Disque » et « Type de disque » en
# gardent le résumé texte (affichage, recherche, compatibilité avec l'import GLPI).
CLES_CONFIG = [c for c, _, _ in CONFIG_ORDINATEUR] + ["Disques"]
NB_DISQUES_MAX = 6
TYPES_DISQUE = [("SSD", "SSD"), ("NVMe", "SSD NVMe"), ("HDD", "Disque dur (HDD)"), ("eMMC", "eMMC"),
                ("Autre", "Autre")]
ARCHITECTURES = [("64 bits", "64 bits (x64)"), ("32 bits", "32 bits (x86)"), ("ARM64", "ARM 64 bits")]


def architecture_normalisee(v):
    """« 64-bit », « 64 bits », « x64 », « AMD64 » → « 64 bits » ; « 32 bits », « x86 » → « 32 bits » ; ARM → « ARM64 »."""
    t = str(v or "").strip().lower()
    if not t:
        return ""
    if "arm" in t or "aarch" in t:
        return "ARM64"
    if "64" in t:
        return "64 bits"
    if "32" in t or "86" in t:
        return "32 bits"
    return str(v).strip()


def type_disque_normalise(v):
    t = str(v or "").strip().lower()
    if not t:
        return ""
    if "nvme" in t:
        return "NVMe"
    if "ssd" in t or "solid" in t:
        return "SSD"
    if "hdd" in t or "hard" in t or "rpm" in t:
        return "HDD"
    if "emmc" in t or "mmc" in t:
        return "eMMC"
    return "Autre"


def disques_de(carac):
    """Liste des disques d'un équipement, depuis la liste détaillée ou, à défaut, les résumés texte."""
    carac = carac or {}
    liste = carac.get("Disques")
    if isinstance(liste, list):
        return [{"taille": str(d.get("taille") or "").strip(), "type": type_disque_normalise(d.get("type"))}
                for d in liste if isinstance(d, dict) and (d.get("taille") or d.get("type"))]
    tailles = [x.strip() for x in str(carac.get("Disque") or "").split("+") if x.strip()]
    types = [type_disque_normalise(x) for x in str(carac.get("Type de disque") or "").split("+") if x.strip()]
    if not tailles:
        return [{"taille": "", "type": types[0]}] if len(types) == 1 else []
    if len(types) == len(tailles):
        return [{"taille": t, "type": ty} for t, ty in zip(tailles, types)]
    return [{"taille": t, "type": types[0] if len(types) == 1 else ""} for t in tailles]


def resume_stockage(disques):
    """[{256 Go, SSD}, {1 To, HDD}] → « 256 Go SSD + 1 To HDD »."""
    return " + ".join(" ".join(x for x in (d.get("taille"), d.get("type")) if x) for d in disques if d.get("taille")
                      or d.get("type"))


def ecrire_disques(carac, disques):
    """Enregistre la liste détaillée et met à jour les résumés « Disque » / « Type de disque »."""
    disques = [d for d in disques if d.get("taille") or d.get("type")][:NB_DISQUES_MAX * 2]
    for cle in ("Disques", "Disque", "Type de disque"):
        carac.pop(cle, None)
    if disques:
        carac["Disques"] = disques
        tailles = [d["taille"] for d in disques if d.get("taille")]
        types = [d["type"] for d in disques if d.get("type")]
        if tailles:
            carac["Disque"] = " + ".join(tailles)
        if types:
            carac["Type de disque"] = " + ".join(types)
    return carac
FAMILLES_ORDINATEUR = {Famille.POSTE, Famille.SERVEUR}


def est_ordinateur(equipement):
    return bool(equipement and equipement.categorie_id and equipement.categorie.famille in FAMILLES_ORDINATEUR)


def taille_lisible(mo):
    """Mo → « 512 Go » / « 1 To »."""
    try:
        mo = float(mo)
    except (TypeError, ValueError):
        return ""
    if mo <= 0:
        return ""
    go = mo / 1024
    if go >= 1000:
        to = go / 1024
        return f"{to:.1f}".rstrip("0").rstrip(".") + " To"
    return f"{round(go)} Go"
