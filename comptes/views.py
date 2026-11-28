"""Page « Active Directory » : connexion à l'annuaire, test, aperçu (OU → entités) et synchronisation."""
import logging

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import redirect, render

from core.models import Parametre
from core.permissions import gestion_requise
from .models import Utilisateur

log = logging.getLogger("parcinfo.ad")

# Valeurs proposées par défaut pour le domaine LNHC (modifiables)
DEFAUTS = {"AD_SERVER": "ldaps://vm-dc01.lnhc.adds", "AD_DOMAIN": "lnhc.adds", "AD_BASE_DN": "DC=lnhc,DC=adds"}
CHAMPS = [("AD_SERVER", "Serveur (ldap:// ou ldaps://)"), ("AD_DOMAIN", "Domaine"), ("AD_BASE_DN", "Base de recherche (DN)"),
          ("AD_BIND_USER", "Compte de service (lecture de l'annuaire)"),
          ("AD_USER_FILTER", "Filtre des comptes")]


def _config():
    cfg = {cle: (Parametre.get(cle) or DEFAUTS.get(cle, "")) for cle, _ in CHAMPS}
    cfg["AD_ENABLED"] = bool(Parametre.get("AD_ENABLED"))
    cfg["mot_de_passe_defini"] = bool(Parametre.get("AD_BIND_PASSWORD"))
    return cfg


def _enregistrer(cle, valeur, description):
    Parametre.objects.update_or_create(cle=cle, defaults={"valeur": valeur, "description": description})


@gestion_requise
def page(request):
    if not request.user.est_super_admin:
        raise PermissionDenied("La configuration Active Directory est réservée aux super-administrateurs.")
    from . import ad
    apercu = None
    if request.method == "POST":
        action = request.POST.get("action")
        for cle, libelle in CHAMPS:
            valeur = request.POST.get(cle, "").strip()
            if valeur:
                _enregistrer(cle, valeur, libelle)
            else:  # vide : valeur par défaut (fichier .env)
                Parametre.objects.filter(cle=cle).delete()
        if request.POST.get("AD_BIND_PASSWORD"):
            _enregistrer("AD_BIND_PASSWORD", request.POST["AD_BIND_PASSWORD"], "Mot de passe du compte de service AD")
        _enregistrer("AD_ENABLED", "1" if request.POST.get("AD_ENABLED") else "0", "Connexion avec le mot de passe AD")
        try:
            if action == "tester":
                messages.success(request, ad.tester_connexion()[1])
            elif action == "apercu":
                apercu = ad.apercu()
            elif action == "synchroniser":
                st = ad.synchroniser()
                messages.success(request, f"Synchronisation terminée : {st['lus']} compte(s) lu(s), {st['crees']} créé(s), "
                                          f"{st['maj']} mis à jour, {st['desactives']} désactivé(s).")
                return redirect("ad_config")
            else:
                messages.success(request, "Paramètres Active Directory enregistrés.")
                return redirect("ad_config")
        except Exception as e:  # noqa: BLE001 – erreur LDAP affichée telle quelle à l'administrateur
            log.warning("Active Directory : %s", e)
            messages.error(request, f"Active Directory : {e}")
    stats = {"ad": Utilisateur.objects.filter(source=Utilisateur.Source.AD).count(),
             "lies": Utilisateur.objects.exclude(compte_ad="").filter(source=Utilisateur.Source.LOCAL).count(),
             "sans_entite": Utilisateur.objects.filter(source=Utilisateur.Source.AD, entite__isnull=True).count()}
    cfg = _config()
    return render(request, "gestion/active_directory.html", {
        "cfg": cfg, "champs": [(cle, libelle, cfg[cle]) for cle, libelle in CHAMPS], "apercu": apercu, "stats": stats, "page": "ad"})
