"""Formulaire d'équipement avec la configuration matérielle en champs dédiés (stockés dans caracteristiques)."""
from django import forms

from .configuration import CLES_CONFIG, CONFIG_ORDINATEUR
from .models import Equipement

CHAMPS_CONFIG = [f"config_{i}" for i in range(len(CONFIG_ORDINATEUR))]


class _BaseEquipementForm(forms.ModelForm):
    class Meta:
        model = Equipement
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        carac = dict((self.instance.caracteristiques or {}) if self.instance else {})
        for nom, cle in zip(CHAMPS_CONFIG, CLES_CONFIG):
            if nom in self.fields:
                self.fields[nom].initial = carac.get(cle, "")
        if "caracteristiques" in self.fields:
            f = self.fields["caracteristiques"]
            f.required = False
            f.help_text = ("Autres informations libres (format JSON). La configuration matérielle se saisit "
                           "dans la section dédiée.")
            # Le JSON n'affiche que les informations hors configuration (pas de double saisie)
            self.initial["caracteristiques"] = {k: v for k, v in carac.items() if k not in CLES_CONFIG}

    def clean(self):
        donnees = super().clean()
        if "caracteristiques" in self.fields:
            carac = {k: v for k, v in (donnees.get("caracteristiques") or {}).items() if k not in CLES_CONFIG}
        else:
            carac = dict(self.instance.caracteristiques or {})
        anciennes = self.instance.caracteristiques or {}
        for nom, cle in zip(CHAMPS_CONFIG, CLES_CONFIG):
            if nom in self.fields:
                valeur = (donnees.get(nom) or "").strip()
                if valeur:
                    carac[cle] = valeur
            elif cle in anciennes:
                carac[cle] = anciennes[cle]
        donnees["caracteristiques"] = carac
        return donnees


# Champs de configuration déclarés sur la classe (nécessaire pour l'administration)
EquipementForm = type("EquipementForm", (_BaseEquipementForm,), {
    nom: forms.CharField(label=libelle, required=False, max_length=200, help_text=aide)
    for nom, (_, libelle, aide) in zip(CHAMPS_CONFIG, CONFIG_ORDINATEUR)
})
