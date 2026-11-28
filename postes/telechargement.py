"""Page « Installer l'agent » : paquets Windows / Linux préconfigurés (serveur, clé, entité, certificat)."""
import io
import os
import re
import secrets
import tarfile
import time
import zipfile

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_POST

from comptes.models import Role
from core.models import Parametre
from core.permissions import entites_perimetre, gestion_requise

DOSSIER_AGENT = settings.BASE_DIR / "agent"


def peut_telecharger(user):
    """Le paquet contient la clé d'enregistrement : super-administrateurs et administrateurs d'entité."""
    return user.est_super_admin or Role.ADMIN_DR in user.codes_roles()


def _cle():
    return str(Parametre.get("POSTES_CLE_ENROLEMENT") or "")


def _certificat():
    chemin = settings.POSTES_CA_CERT
    if chemin and os.path.isfile(chemin):
        with open(chemin, "rb") as f:
            return f.read()
    return None


def _serveur(request):
    """Adresse vue par l'agent : celle utilisée pour ouvrir cette page (nom ou IP), en HTTPS."""
    choix = request.GET.get("serveur") or request.POST.get("serveur")
    if choix and re.fullmatch(r"https?://[\w.\-:\[\]]+", choix):
        return choix.rstrip("/")
    return f"{request.scheme}://{request.get_host()}"


def _entite(request):
    code = (request.GET.get("entite") or "").strip()
    return code if re.fullmatch(r"[\w.\-]{0,30}", code) else ""


def _ps(valeur):
    return valeur.replace("'", "''")


@gestion_requise
def page(request):
    user = request.user
    cle = _cle()
    serveurs = [f"{request.scheme}://{request.get_host()}"]
    if settings.APP_URL.rstrip("/") not in serveurs:
        serveurs.append(settings.APP_URL.rstrip("/"))
    serveur = _serveur(request)
    entite = _entite(request)
    commande = (f"powershell -ExecutionPolicy Bypass -File Installer-Agent.ps1 -Serveur {serveur} "
                f"-Cle \"<clé>\"" + (f" -Entite {entite}" if entite else ""))
    return render(request, "gestion/installer_agent.html", {
        "autorise": peut_telecharger(user), "cle_definie": bool(cle), "cle": cle if user.est_super_admin else "",
        "serveurs": serveurs, "serveur": serveur, "entite": entite,
        "entites": entites_perimetre(user).filter(actif=True).order_by("chemin"),
        "certificat": _certificat() is not None, "commande": commande,
        "approbation_auto": Parametre.get("POSTES_APPROBATION_AUTO"),
        "intervalle": settings.POSTES_INTERVALLE_MINUTES, "page": "agent",
        "url_agents": "/admin/postes/agent/?statut__exact=EN_ATTENTE"})


@require_POST
@gestion_requise
def generer_cle(request):
    if not request.user.est_super_admin:
        raise PermissionDenied
    p, _ = Parametre.objects.get_or_create(cle="POSTES_CLE_ENROLEMENT",
                                           defaults={"description": "Clé d'enregistrement des agents"})
    p.valeur = secrets.token_urlsafe(32)
    p.save()
    messages.success(request, "Nouvelle clé d'enregistrement générée. Les postes déjà installés ne sont pas concernés ; "
                              "les anciens paquets téléchargés ne permettent plus d'enregistrer de nouveaux postes.")
    return redirect("agent_telechargement")


def _verifier(request):
    if not peut_telecharger(request.user):
        raise PermissionDenied("Réservé aux administrateurs : le paquet contient la clé d'enregistrement.")
    cle = _cle()
    if not cle:
        messages.error(request, "Aucune clé d'enregistrement définie : générez-en une avant de télécharger l'agent.")
        return None
    return cle


@gestion_requise
def windows(request):
    cle = _verifier(request)
    if cle is None:
        return redirect("agent_telechargement")
    serveur, entite = _serveur(request), _entite(request)
    args = f"-Serveur '{_ps(serveur)}' -Cle '{_ps(cle)}'" + (f" -Entite '{_ps(entite)}'" if entite else "")
    lanceur = "\r\n".join([
        "@echo off",
        "rem Installation de l'agent ParcMaster - clic droit > Executer en tant qu'administrateur",
        "cd /d \"%~dp0\"",
        f"powershell.exe -NoProfile -ExecutionPolicy Bypass -Command \"& '%~dp0Installer-Agent.ps1' {args}\"",
        "pause", ""])
    lisezmoi = "\r\n".join([
        "AGENT PARCMASTER - WINDOWS", "",
        "Installation sur un poste :",
        "  clic droit sur installer.cmd > Exécuter en tant qu'administrateur.", "",
        "Déploiement par GPO (script de démarrage de l'ordinateur) :",
        "  copier ce dossier sur un partage accessible en lecture aux ordinateurs du domaine, puis",
        "  GPO > Configuration ordinateur > Stratégies > Paramètres Windows > Scripts > Démarrage :",
        "  installer.cmd (le script ne réenregistre pas un poste déjà installé).", "",
        f"Serveur : {serveur}", f"Entité : {entite or '(déduite de la fiche d’inventaire)'}", "",
        "Ce dossier contient la clé d'enregistrement : ne pas le diffuser hors du service informatique.", ""])
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w", zipfile.ZIP_DEFLATED) as z:
        racine = "ParcMaster-Agent-Windows/"
        for nom in ("ParcInfoAgent.ps1", "Installer-Agent.ps1"):
            z.write(DOSSIER_AGENT / "windows" / nom, racine + nom)
        z.writestr(racine + "installer.cmd", lanceur)
        z.writestr(racine + "LISEZMOI.txt", "﻿" + lisezmoi)
        ca = _certificat()
        if ca:
            z.writestr(racine + "parcmaster-ca.crt", ca)
    r = HttpResponse(tampon.getvalue(), content_type="application/zip")
    r["Content-Disposition"] = 'attachment; filename="ParcMaster-Agent-Windows.zip"'
    return r


@gestion_requise
def linux(request):
    cle = _verifier(request)
    if cle is None:
        return redirect("agent_telechargement")
    serveur, entite = _serveur(request), _entite(request)

    def sh(v):
        return "'" + v.replace("'", "'\\''") + "'"
    lanceur = "\n".join([
        "#!/bin/sh", "# Installation de l'agent ParcMaster (à lancer en root : sudo sh installer-parcmaster.sh)",
        'cd "$(dirname "$0")"',
        f"exec sh ./installer.sh --serveur {sh(serveur)} --cle {sh(cle)}" + (f" --entite {sh(entite)}" if entite else ""),
        ""])
    tampon = io.BytesIO()
    with tarfile.open(fileobj=tampon, mode="w:gz") as t:
        def ajouter(nom, donnees, mode=0o644):
            info = tarfile.TarInfo("parcmaster-agent-linux/" + nom)
            info.size, info.mode, info.mtime = len(donnees), mode, int(time.time())
            t.addfile(info, io.BytesIO(donnees))
        ajouter("parcinfo-agent.py", (DOSSIER_AGENT / "linux" / "parcinfo-agent.py").read_bytes(), 0o755)
        ajouter("installer.sh", (DOSSIER_AGENT / "linux" / "installer.sh").read_bytes(), 0o755)
        ajouter("installer-parcmaster.sh", lanceur.encode(), 0o700)
        ca = _certificat()
        if ca:
            ajouter("parcmaster-ca.crt", ca)
    r = HttpResponse(tampon.getvalue(), content_type="application/gzip")
    r["Content-Disposition"] = 'attachment; filename="parcmaster-agent-linux.tar.gz"'
    return r


@gestion_requise
def certificat(request):
    ca = _certificat()
    if ca is None:
        messages.error(request, "Aucun certificat d'autorité interne n'est configuré sur ce serveur.")
        return redirect("agent_telechargement")
    r = HttpResponse(ca, content_type="application/x-x509-ca-cert")
    r["Content-Disposition"] = 'attachment; filename="parcmaster-ca.crt"'
    return r


