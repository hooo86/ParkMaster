"""Formulaire d'équipement avec la configuration matérielle en champs dédiés (stockés dans caracteristiques).

- un ou plusieurs disques : une ligne par disque (taille + type de stockage en liste déroulante) ;
- architecture en liste déroulante (64 bits, 32 bits, ARM64).
"""
from django import forms

from .configuration import (ARCHITECTURES, CLES_CONFIG, CONFIG_ORDINATEUR, NB_DISQUES_MAX, TYPES_DISQUE,
                            architecture_normalisee, disques_de, ecrire_disques)
from .models import Equipement

# Champs simples (une valeur) : tout sauf le stockage, saisi disque par disque
CONFIG_SIMPLE = [(cle, libelle, aide) for cle, libelle, aide in CONFIG_ORDINATEUR if cle not in ("Disque", "Type de disque")]
CHAMP_PAR_CLE = {cle: f"config_{i}" for i, (cle, _, _) in enumerate(CONFIG_SIMPLE)}
CHAMPS_DISQUES = [(f"disque_{i}_taille", f"disque_{i}_type") for i in range(1, NB_DISQUES_MAX + 1)]

# Ordre d'affichage dans l'administration (un tuple = une ligne : taille et type du même disque côte à côte)
CHAMPS_CONFIG = []
for _cle, _, _ in CONFIG_ORDINATEUR:
    if _cle == "Disque":
        CHAMPS_CONFIG += CHAMPS_DISQUES
    elif _cle in CHAMP_PAR_CLE:
        CHAMPS_CONFIG.append(CHAMP_PAR_CLE[_cle])
CHAMPS_CONFIG_PLATS = [n for c in CHAMPS_CONFIG for n in (c if isinstance(c, tuple) else (c,))]


class _BaseEquipementForm(forms.ModelForm):
    class Meta:
        model = Equipement
        fields = "__all__"

    class Media:
        js = ("js/disques.js",)

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        carac = dict((self.instance.caracteristiques or {}) if self.instance else {})
        for cle, nom in CHAMP_PAR_CLE.items():
            if nom in self.fields:
                valeur = carac.get(cle, "")
                if cle == "Architecture":
                    valeur = architecture_normalisee(valeur)
                    connus = {v for v, _ in ARCHITECTURES}
                    if valeur and valeur not in connus:  # valeur importée hors liste : proposée telle quelle
                        self.fields[nom].choices = list(self.fields[nom].choices) + [(valeur, valeur)]
                self.fields[nom].initial = valeur
        for (n_taille, n_type), d in zip(CHAMPS_DISQUES, disques_de(carac)):
            if n_taille in self.fields:
                self.fields[n_taille].initial = d.get("taille", "")
                self.fields[n_type].initial = d.get("type", "")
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
        for cle, nom in CHAMP_PAR_CLE.items():
            if nom in self.fields:
                valeur = (donnees.get(nom) or "").strip()
                if valeur:
                    carac[cle] = valeur
            elif cle in anciennes:
                carac[cle] = anciennes[cle]
        if CHAMPS_DISQUES[0][0] in self.fields:
            disques = []
            for n_taille, n_type in CHAMPS_DISQUES:
                taille, type_ = (donnees.get(n_taille) or "").strip(), (donnees.get(n_type) or "").strip()
                if taille or type_:
                    disques.append({"taille": taille, "type": type_})
            ecrire_disques(carac, disques)
        else:
            for cle in ("Disques", "Disque", "Type de disque"):
                if cle in anciennes:
                    carac[cle] = anciennes[cle]
        donnees["caracteristiques"] = carac
        return donnees


def _champ(cle, libelle, aide):
    if cle == "Architecture":
        return forms.ChoiceField(label=libelle, required=False, choices=[("", "—")] + ARCHITECTURES)
    return forms.CharField(label=libelle, required=False, max_length=200, help_text=aide)


_champs = {CHAMP_PAR_CLE[cle]: _champ(cle, libelle, aide) for cle, libelle, aide in CONFIG_SIMPLE}
for _i, (_n_taille, _n_type) in enumerate(CHAMPS_DISQUES, start=1):
    _champs[_n_taille] = forms.CharField(label=f"Disque {_i}", required=False, max_length=50,
                                         help_text="ex. 512 Go, 1 To" if _i == 1 else "")
    _champs[_n_type] = forms.ChoiceField(label="Type", required=False, choices=[("", "—")] + TYPES_DISQUE)

# Champs de configuration déclarés sur la classe (nécessaire pour l'administration)
EquipementForm = type("EquipementForm", (_BaseEquipementForm,), _champs)
