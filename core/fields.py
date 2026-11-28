"""Champ de modèle chiffré (Fernet / AES) pour les données sensibles."""
import base64
import hashlib

from cryptography.fernet import Fernet, InvalidToken
from django.conf import settings
from django.db import models

PREFIXE = "enc::"


def _fernet():
    cle = settings.FIELD_ENCRYPTION_KEY
    if not cle:
        cle = base64.urlsafe_b64encode(hashlib.sha256(settings.SECRET_KEY.encode()).digest()).decode()
    return Fernet(cle.encode() if isinstance(cle, str) else cle)


def chiffrer(valeur: str) -> str:
    if not valeur:
        return valeur
    return PREFIXE + _fernet().encrypt(valeur.encode()).decode()


def dechiffrer(valeur: str) -> str:
    if not valeur or not valeur.startswith(PREFIXE):
        return valeur
    try:
        return _fernet().decrypt(valeur[len(PREFIXE):].encode()).decode()
    except InvalidToken:
        return ""


class EncryptedTextField(models.TextField):
    """Stocke le texte chiffré en base, le restitue en clair dans Python."""

    def from_db_value(self, value, expression, connection):
        return dechiffrer(value)

    def to_python(self, value):
        if isinstance(value, str):
            return dechiffrer(value)
        return value

    def get_prep_value(self, value):
        value = super().get_prep_value(value)
        if value and not str(value).startswith(PREFIXE):
            return chiffrer(str(value))
        return value
