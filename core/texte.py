"""Normalisation de noms d'entités (comparaisons tolérantes : casse, accents, mots génériques)."""
import re
import unicodedata

MOTS_VIDES = {"unite", "antenne", "direction", "regionale", "generale", "dr", "de", "du", "d", "el", "la", "le", "l", "des"}


def norm(texte):
    t = unicodedata.normalize("NFKD", str(texte or "")).encode("ascii", "ignore").decode().lower()
    return re.sub(r"[^a-z0-9]+", " ", t).strip()


def cle_lieu(nom):
    """« Unité SIDI Bel Abbes » → « sidibelabbes » (mots génériques et séparateurs retirés)."""
    return "".join(m for m in norm(nom).split() if m not in MOTS_VIDES)
