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
CLES_CONFIG = [c for c, _, _ in CONFIG_ORDINATEUR]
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
