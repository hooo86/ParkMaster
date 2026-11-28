"""Accès distant aux postes Windows avec les outils natifs :

- « Prendre la main » : Assistance à distance proposée (msra /offerRA). Le technicien voit et contrôle la session
  ouverte ; l'utilisateur doit accepter à chaque fois. L'agent autorise « Admins du domaine » et les groupes
  du paramètre POSTES_ASSISTANCE_GROUPES.
- « Bureau à distance » : fichier .rdp (mstsc). L'agent n'active RDP (avec NLA) que sur les postes où il est demandé.

Le navigateur ne peut pas lancer msra.exe : un petit « lanceur » (protocole parcmaster://, installé une fois par
technicien, sans droits administrateur) fait le lien. Chaque ouverture est inscrite au journal d'audit.
"""
import re

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse

from comptes.models import Role
from core.permissions import filtrer_perimetre, gestion_requise
from . import services
from .models import Agent, SystemeExploitation

NOM_HOTE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9.\-]{0,252}$")


def peut_acceder(user):
    return user.is_authenticated and (user.est_super_admin or bool(user.codes_roles() & {Role.ADMIN_DR, Role.TECHNICIEN}))


def _agent(request, pk):
    if not peut_acceder(request.user):
        raise PermissionDenied
    qs = Agent.objects.filter(os=SystemeExploitation.WINDOWS, statut=Agent.Statut.ACTIF)
    if not request.user.est_super_admin:
        qs = filtrer_perimetre(qs, request.user)
    return get_object_or_404(qs, pk=pk)


def nom_reseau(agent):
    """Nom complet du poste (PC-01.lnhc.adds) : nécessaire à l'authentification Kerberos de l'assistance."""
    domaine = str((agent.inventaire or {}).get("domaine") or "").strip().lower()
    nom = agent.hostname
    if domaine and "." in domaine and domaine != "workgroup":
        nom = f"{agent.hostname}.{domaine}"
    return nom if NOM_HOTE.match(nom) else (str(agent.adresse_ip or "") or agent.hostname)


def _journaliser(request, agent, texte):
    from core.audit import _journal
    from core.models import JournalAudit
    _journal(JournalAudit.Action.ACTION, agent, description=f"{texte} par {request.user} ({nom_reseau(agent)})")


@gestion_requise
def prendre_la_main(request, pk):
    agent = _agent(request, pk)
    _journaliser(request, agent, "Prise en main à distance demandée")
    etat = agent.acces_distant or {}
    return render(request, "postes/acces_distant.html", {
        "agent": agent, "cible": nom_reseau(agent), "mode": "assistance", "etat": etat,
        "lien": f"parcmaster://assistance/{nom_reseau(agent)}",
        "commande": f"msra.exe /offerRA {nom_reseau(agent)}",
        "pret": bool(etat.get("assistance")), "groupes": services.acces_distant_souhaite(agent)["groupes"],
    })


@gestion_requise
def bureau_a_distance(request, pk):
    agent = _agent(request, pk)
    etat = agent.acces_distant or {}
    if request.method == "POST":
        agent.rdp_autorise = request.POST.get("autoriser") == "1"
        agent.save(update_fields=["rdp_autorise", "updated_at"])
        _journaliser(request, agent, "Bureau à distance " + ("autorisé" if agent.rdp_autorise else "retiré"))
        messages.success(request, "Demande enregistrée : l'agent l'appliquera à son prochain contact (≤ 5 min)."
                         if agent.rdp_autorise else "Le Bureau à distance sera désactivé au prochain contact.")
        return redirect("postes_bureau_a_distance", pk=agent.pk)
    if request.GET.get("fichier") == "rdp":
        _journaliser(request, agent, "Connexion Bureau à distance")
        cible = nom_reseau(agent)
        contenu = "\r\n".join([
            f"full address:s:{cible}", "prompt for credentials:i:1", "authentication level:i:2",
            "enablecredsspsupport:i:1", "screen mode id:i:2", "use multimon:i:0", "audiomode:i:0",
            "redirectclipboard:i:1", "redirectprinters:i:0", "redirectdrives:i:0", "autoreconnection enabled:i:1",
        ]) + "\r\n"
        r = HttpResponse(contenu.encode("utf-16"), content_type="application/x-rdp")
        r["Content-Disposition"] = f'attachment; filename="{agent.hostname}.rdp"'
        return r
    return render(request, "postes/acces_distant.html", {
        "agent": agent, "cible": nom_reseau(agent), "mode": "rdp", "etat": etat,
        "lien": reverse("postes_bureau_a_distance", args=[agent.pk]) + "?fichier=rdp",
        "commande": f"mstsc.exe /v:{nom_reseau(agent)}",
        "pret": bool(etat.get("rdp")),
    })


LANCEUR = r"""<#
  Lanceur ParcMaster (poste du technicien) : ouvre l'Assistance à distance ou le Bureau à distance
  depuis les boutons de ParcMaster (liens parcmaster://). À exécuter une fois, sans droits administrateur :
    powershell -ExecutionPolicy Bypass -File Installer-Lanceur-ParcMaster.ps1
  Désinstallation : même commande avec -Desinstaller
#>
param([switch]$Desinstaller)
$ErrorActionPreference = 'Stop'
$dossier = Join-Path $env:LOCALAPPDATA 'ParcMaster'
$cle = 'HKCU:\Software\Classes\parcmaster'
if ($Desinstaller) {
    Remove-Item $cle -Recurse -Force -ErrorAction SilentlyContinue
    Remove-Item $dossier -Recurse -Force -ErrorAction SilentlyContinue
    Write-Host 'Lanceur ParcMaster désinstallé.'; exit 0
}
New-Item -ItemType Directory -Force -Path $dossier | Out-Null
$lanceur = Join-Path $dossier 'lanceur.ps1'
@'
param([string]$Url)
# parcmaster://assistance/PC-01.lnhc.adds  ou  parcmaster://rdp/PC-01.lnhc.adds
$u = [Uri]::UnescapeDataString([string]$Url) -replace '^parcmaster:/*', ''
$parties = $u.Trim('/').Split('/')
if ($parties.Count -lt 2) { exit 1 }
$action = $parties[0].ToLower(); $hote = $parties[1]
if ($hote -notmatch '^[A-Za-z0-9][A-Za-z0-9\.\-]{0,252}$') { exit 1 }   # nom d'hôte ou IP uniquement
switch ($action) {
    'assistance' { Start-Process "$env:SystemRoot\System32\msra.exe" -ArgumentList '/offerRA', $hote }
    'rdp'        { Start-Process "$env:SystemRoot\System32\mstsc.exe" -ArgumentList "/v:$hote" }
}
'@ | Set-Content -Path $lanceur -Encoding UTF8
New-Item -Path "$cle\shell\open\command" -Force | Out-Null
Set-ItemProperty -Path $cle -Name '(Default)' -Value 'URL:ParcMaster'
Set-ItemProperty -Path $cle -Name 'URL Protocol' -Value ''
Set-ItemProperty -Path "$cle\shell\open\command" -Name '(Default)' -Value ("`"$env:SystemRoot\System32\WindowsPowerShell\v1.0\powershell.exe`" -NoProfile -WindowStyle Hidden -ExecutionPolicy Bypass -File `"$lanceur`" `"%1`"")
Write-Host 'Lanceur ParcMaster installé : les boutons « Prendre la main » ouvrent maintenant l''Assistance à distance.'
"""


@gestion_requise
def lanceur(request):
    if not peut_acceder(request.user):
        raise PermissionDenied
    r = HttpResponse(("﻿" + LANCEUR.replace("\n", "\r\n")).encode("utf-8"), content_type="application/octet-stream")
    r["Content-Disposition"] = 'attachment; filename="Installer-Lanceur-ParcMaster.ps1"'
    return r


def _encode(script):
    """Script PowerShell → argument de -EncodedCommand (UTF-16 LE en base64)."""
    import base64
    return base64.b64encode(script.encode("utf-16-le")).decode()


def lanceur_cmd_contenu():
    """Installateur du lanceur en un fichier .cmd : double-clic, sans droits administrateur, sans commande à taper.
    Le script PowerShell y est embarqué (-EncodedCommand) ; « /desinstaller » en argument le retire."""
    corps = LANCEUR.split("#>", 1)[1].replace("param([switch]$Desinstaller)", "", 1)
    installer = _encode("$Desinstaller = $false\n" + corps)
    desinstaller = _encode("$Desinstaller = $true\n" + corps)
    lignes = [
        "@echo off",
        "rem Lanceur ParcMaster : ouvre l'Assistance a distance (msra) et le Bureau a distance (mstsc)",
        "rem depuis les boutons de ParcMaster. Double-cliquer pour installer (utilisateur courant, sans droits",
        "rem administrateur). Pour le retirer : Installer-Lanceur-ParcMaster.cmd /desinstaller",
        'if /i "%~1"=="/desinstaller" goto desinstaller',
        f"powershell.exe -NoProfile -ExecutionPolicy Bypass -EncodedCommand {installer}",
        "goto fin",
        ":desinstaller",
        f"powershell.exe -NoProfile -ExecutionPolicy Bypass -EncodedCommand {desinstaller}",
        ":fin",
        "echo.",
        "pause",
    ]
    return "\r\n".join(lignes) + "\r\n"


@gestion_requise
def lanceur_cmd(request):
    if not peut_acceder(request.user):
        raise PermissionDenied
    r = HttpResponse(lanceur_cmd_contenu().encode("ascii"), content_type="application/octet-stream")
    r["Content-Disposition"] = 'attachment; filename="Installer-Lanceur-ParcMaster.cmd"'
    return r
