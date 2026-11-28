"""Outils ajoutés à toutes les listes de l'administration :

- colonnes à afficher, choisies par chaque utilisateur (bouton « Colonnes ») ;
- actions par lot : « Modifier un champ en lot… » et « Exporter en CSV » (en plus de la suppression) ;
- historique complet de chaque fiche : journal d'audit (avant → après), quelle que soit l'origine de la modification.

Appliqué dans GestionConfig.ready(), une fois tous les écrans d'administration enregistrés.
"""
import csv
import types

from django import forms
from django.contrib.auth import get_user_model
from django.contrib import admin, messages
from django.contrib.admin.utils import label_for_field, lookup_field
from django.core.exceptions import PermissionDenied
from django.db import models
from django.http import HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import path
from django.utils import timezone
from django.utils.html import strip_tags

TYPES_EXCLUS = (models.TextField, models.JSONField, models.FileField, models.BinaryField)
CHAMPS_EXCLUS = {"password", "created_by", "chemin", "jeton_hash", "sha256", "ad_guid", "preferences", "cle", "valeur",
                 "identifiant"}


def _label(modele):
    return modele._meta.label_lower


# ---------------------------------------------------------------------------
# Colonnes à afficher
# ---------------------------------------------------------------------------
def colonnes_possibles(ma):
    """Colonnes de la liste d'origine, puis champs simples du modèle."""
    res = []
    for nom in ma.__class__.list_display:
        if nom != "action_checkbox" and nom not in res:
            res.append(nom)
    for f in ma.model._meta.concrete_fields:
        if f.name in res or f.name in CHAMPS_EXCLUS or isinstance(f, TYPES_EXCLUS) or f.primary_key:
            continue
        res.append(f.name)
    return res


def _libelle(ma, nom):
    try:
        return str(label_for_field(nom, ma.model, ma)).capitalize()
    except Exception:  # noqa: BLE001
        return nom


def get_list_display(ma, request):
    choix = (getattr(request.user, "preferences", None) or {}).get("colonnes", {}).get(_label(ma.model))
    if choix:
        possibles = colonnes_possibles(ma)
        retenues = [c for c in choix if c in possibles]
        if retenues:
            return retenues
    return ma.__class__.list_display


def vue_colonnes(ma, request):
    if not ma.has_view_or_change_permission(request):
        raise PermissionDenied
    possibles = colonnes_possibles(ma)
    defaut = [c for c in ma.__class__.list_display if c != "action_checkbox"]
    url_liste = f"../?{request.GET.get('retour', '')}"
    if request.method == "POST":
        prefs = dict(request.user.preferences or {})
        colonnes = dict(prefs.get("colonnes", {}))
        if request.POST.get("action") == "defaut":
            colonnes.pop(_label(ma.model), None)
        else:
            ordre = [c for c in request.POST.get("ordre", "").split(",") if c in possibles]
            coches = [c for c in ordre if c in request.POST.getlist("colonnes")] or \
                [c for c in possibles if c in request.POST.getlist("colonnes")]
            if not coches:
                messages.error(request, "Choisissez au moins une colonne.")
                return HttpResponseRedirect(request.get_full_path())
            colonnes[_label(ma.model)] = coches
        prefs["colonnes"] = colonnes
        get_user_model().objects.filter(pk=request.user.pk).update(preferences=prefs)
        messages.success(request, "Colonnes enregistrées.")
        return HttpResponseRedirect(url_liste)
    actuelles = list(get_list_display(ma, request))
    lignes = [{"nom": c, "libelle": _libelle(ma, c), "coche": c in actuelles} for c in actuelles if c in possibles]
    lignes += [{"nom": c, "libelle": _libelle(ma, c), "coche": False} for c in possibles if c not in actuelles]
    return TemplateResponse(request, "admin/outils/colonnes.html", {
        **ma.admin_site.each_context(request), "opts": ma.model._meta, "title": "Colonnes à afficher",
        "lignes": lignes, "defaut": [_libelle(ma, c) for c in defaut], "url_liste": url_liste})


# ---------------------------------------------------------------------------
# Actions par lot (disponibles sur toutes les listes)
# ---------------------------------------------------------------------------
@admin.action(description="Exporter en CSV")
def exporter_csv(ma, request, queryset):
    colonnes = [c for c in ma.get_list_display(request) if c != "action_checkbox"]
    r = HttpResponse(content_type="text/csv; charset=utf-8")
    nom = ma.model._meta.verbose_name_plural.replace(" ", "-")
    r["Content-Disposition"] = f'attachment; filename="{nom}-{timezone.localdate():%Y%m%d}.csv"'
    r.write("﻿")
    w = csv.writer(r, delimiter=";")
    w.writerow([_libelle(ma, c) for c in colonnes])
    for obj in queryset:
        ligne = []
        for c in colonnes:
            try:
                _, _, valeur = lookup_field(c, obj, ma)
            except Exception:  # noqa: BLE001
                valeur = ""
            if isinstance(valeur, bool):
                valeur = "oui" if valeur else "non"
            ligne.append(strip_tags(str(valeur if valeur is not None else "")))
        w.writerow(ligne)
    return r


def champs_modifiables(ma, request):
    res = []
    for f in ma.model._meta.concrete_fields:
        if (f.name in CHAMPS_EXCLUS or f.primary_key or f.unique or not f.editable or isinstance(f, TYPES_EXCLUS)
                or f.name in (ma.get_readonly_fields(request) or ())):
            continue
        res.append(f)
    return res


class ChoixChamp(forms.Form):
    champ = forms.ChoiceField(label="Champ à modifier")


@admin.action(description="Modifier un champ en lot…")
def modifier_en_lot(ma, request, queryset):
    if not ma.has_change_permission(request):
        raise PermissionDenied
    champs = {f.name: f for f in champs_modifiables(ma, request)}
    if not champs:
        ma.message_user(request, "Aucun champ ne peut être modifié en lot sur cette liste.", messages.WARNING)
        return None
    nom = request.POST.get("champ")
    form_valeur = None
    if nom in champs:
        FormValeur = forms.modelform_factory(ma.model, fields=[nom])
        if request.POST.get("appliquer"):
            form_valeur = FormValeur(request.POST)
            if form_valeur.is_valid():
                valeur = form_valeur.cleaned_data[nom]
                n, refus = 0, 0
                for obj in queryset:
                    if not ma.has_change_permission(request, obj):
                        refus += 1
                        continue
                    setattr(obj, nom, valeur)
                    obj.save()  # signaux et journal d'audit
                    n += 1
                ma.message_user(request, f"« {champs[nom].verbose_name} » modifié sur {n} élément(s)."
                                + (f" {refus} refusé(s) (hors de vos droits)." if refus else ""))
                return None
        else:
            form_valeur = FormValeur()
    return TemplateResponse(request, "admin/outils/modifier_en_lot.html", {
        **ma.admin_site.each_context(request), "opts": ma.model._meta, "title": "Modifier un champ en lot",
        "objets": queryset, "nombre": queryset.count(), "champs": [(f.name, str(f.verbose_name).capitalize())
                                                                     for f in champs.values()],
        "champ": nom if nom in champs else "", "form_valeur": form_valeur,
        "action": request.POST.get("action", "modifier_en_lot"),
        "selection": request.POST.getlist(admin.helpers.ACTION_CHECKBOX_NAME),
        "tout": request.POST.get("select_across", "0")})


# ---------------------------------------------------------------------------
# Historique : journal d'audit de la fiche
# ---------------------------------------------------------------------------
_history_view_origine = admin.ModelAdmin.history_view


def history_view(self, request, object_id, extra_context=None):
    from django.contrib.contenttypes.models import ContentType
    from core.models import JournalAudit
    ct = ContentType.objects.get_for_model(self.model)
    entrees = []
    for j in JournalAudit.objects.filter(content_type=ct, object_id=str(object_id)).select_related("utilisateur")[:300]:
        avant, apres = j.avant or {}, j.apres or {}
        champs = []
        for cle in sorted(set(avant) | set(apres)):
            try:
                libelle = str(self.model._meta.get_field(cle).verbose_name).capitalize()
            except Exception:  # noqa: BLE001
                libelle = cle
            champs.append({"champ": libelle, "avant": avant.get(cle, ""), "apres": apres.get(cle, "")})
        entrees.append({"j": j, "champs": champs})
    extra = {**(extra_context or {}), "journal": entrees}
    return _history_view_origine(self, request, object_id, extra)


# ---------------------------------------------------------------------------
# Application à tous les écrans d'administration
# ---------------------------------------------------------------------------
def installer(site=None):
    site = site or admin.site
    site.add_action(exporter_csv, "exporter_csv")
    site.add_action(modifier_en_lot, "modifier_en_lot")
    admin.ModelAdmin.history_view = history_view
    for modele, ma in site._registry.items():
        if getattr(ma, "_outils_installes", False):
            continue
        ma._outils_installes = True
        ma.get_list_display = types.MethodType(get_list_display, ma)
        urls_origine = ma.get_urls

        def get_urls(self, _origine=urls_origine):
            info = (self.model._meta.app_label, self.model._meta.model_name)
            return [path("colonnes/", self.admin_site.admin_view(lambda r, s=self: vue_colonnes(s, r)),
                         name="%s_%s_colonnes" % info)] + _origine()
        ma.get_urls = types.MethodType(get_urls, ma)
