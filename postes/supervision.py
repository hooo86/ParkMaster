"""Évaluation des règles de supervision, ouverture / clôture des alertes, e-mails et tickets."""

from django.conf import settings
from django.db import IntegrityError, transaction
from django.urls import reverse
from django.utils import timezone

from comptes.models import Role
from notifications.models import Evenement
from notifications.services import notifier, utilisateurs_avec_role
from .models import Agent, AlerteSupervision, RegleSupervision

M = RegleSupervision.Metrique


def _lien(agent):
    return settings.APP_URL.rstrip("/") + reverse("admin:postes_agent_change", args=[agent.pk])


def destinataires(regle, agent):
    dest = list(utilisateurs_avec_role([Role.TECHNICIEN, Role.ADMIN_DR], agent.entite))
    dest += [e.strip() for e in regle.emails_supplementaires.split(",") if e.strip()]
    return dest


def _valeur(regle, releve):
    if regle.metrique == M.CPU:
        return releve.cpu
    if regle.metrique == M.RAM:
        return releve.ram
    if regle.metrique == M.DISQUE:
        return releve.disque_max
    return None


def _depasse(regle, releve):
    """True / False, ou None si la mesure est absente du relevé."""
    if regle.metrique == M.SERVICE:
        etat = (releve.services or {}).get(regle.service)
        if etat is None:
            return None
        return etat.lower() not in ("running", "active", "en cours")
    v = _valeur(regle, releve)
    return None if v is None else v >= regle.seuil


def _message(regle, agent, valeur):
    if regle.metrique == M.SERVICE:
        return f"Service « {regle.service} » arrêté sur {agent.hostname}"
    if regle.metrique == M.HORS_LIGNE:
        return f"{agent.hostname} sans contact depuis {int(valeur)} min"
    libelle = {M.CPU: "Processeur", M.RAM: "Mémoire", M.DISQUE: "Disque"}[regle.metrique]
    return f"{libelle} à {valeur:.0f} % sur {agent.hostname} (seuil {regle.seuil:.0f} %)"


def ouvrir(regle, agent, valeur):
    if AlerteSupervision.objects.filter(agent=agent, regle=regle, date_fin__isnull=True).exists():
        return None
    try:
        with transaction.atomic():
            alerte = AlerteSupervision.objects.create(agent=agent, regle=regle, gravite=regle.gravite,
                                                      valeur=valeur, message=_message(regle, agent, valeur or 0)[:500])
    except IntegrityError:  # ouverte en parallèle par un autre processus
        return None
    if regle.creer_ticket:
        _creer_ticket(alerte)
    notifier(Evenement.POSTE_ALERTE, destinataires(regle, agent), {"alerte": alerte, "agent": agent,
                                                                   "lien": _lien(agent)},
             alerte, cle_dedup=f"poste-alerte-{alerte.pk}")
    return alerte


def fermer(alerte, user=None):
    if alerte.date_fin:
        return
    alerte.date_fin = timezone.now()
    if user is not None and getattr(user, "pk", None):
        alerte.acquittee_par = user
    alerte.save(update_fields=["date_fin", "acquittee_par"])
    if user is None:  # rétablissement automatique : on prévient
        notifier(Evenement.POSTE_RETABLI, destinataires(alerte.regle, alerte.agent),
                 {"alerte": alerte, "agent": alerte.agent, "lien": _lien(alerte.agent)},
                 alerte, cle_dedup=f"poste-retabli-{alerte.pk}")


def _creer_ticket(alerte):
    from support.models import Priorite, Ticket
    from support.services import creer_ticket
    a = alerte.agent
    priorite = Priorite.HAUTE if alerte.gravite == RegleSupervision.Gravite.CRITIQUE else Priorite.NORMALE
    t = creer_ticket(
        titre=f"[Supervision] {alerte.message}",
        description=(f"Alerte ouverte automatiquement par la supervision des postes.\n\n"
                     f"Poste : {a.hostname} ({a.get_os_display()} {a.os_version})\n"
                     f"Utilisateur connecté : {a.utilisateur_connecte or '—'}\n"
                     f"Règle : {alerte.regle}\nValeur mesurée : {alerte.valeur}\n\n{_lien(a)}"),
        priorite=priorite, canal=Ticket.Canal.SYSTEME, entite=a.entite,
        equipements=[a.equipement] if a.equipement_id else None, accuse=False)
    AlerteSupervision.objects.filter(pk=alerte.pk).update(ticket=t)
    alerte.ticket = t


def _regles(agent, metriques):
    return [r for r in RegleSupervision.objects.filter(actif=True, metrique__in=metriques).select_related("entite")
            if r.s_applique_a(agent)]


def evaluer_releve(agent, releve):
    """Appelé à chaque rapport : seuils CPU / RAM / disque / services, et fin des alertes « sans contact »."""
    for alerte in agent.alertes.filter(date_fin__isnull=True, regle__metrique=M.HORS_LIGNE):
        fermer(alerte)
    if agent.statut != Agent.Statut.ACTIF:
        return
    for regle in _regles(agent, [M.CPU, M.RAM, M.DISQUE, M.SERVICE]):
        depasse = _depasse(regle, releve)
        if depasse is None:
            continue
        ouverte = agent.alertes.filter(regle=regle, date_fin__isnull=True).first()
        if not depasse:
            if ouverte:
                fermer(ouverte)
            continue
        if ouverte:
            continue
        n = max(regle.occurrences, 1)
        derniers = list(agent.releves.order_by("-date")[:n])
        if len(derniers) >= n and all(_depasse(regle, r) for r in derniers):
            ouvrir(regle, agent, _valeur(regle, releve))


def verifier_hors_ligne():
    """À lancer périodiquement : postes qui ne contactent plus le serveur."""
    n = 0
    maintenant = timezone.now()
    regles = list(RegleSupervision.objects.filter(actif=True, metrique=M.HORS_LIGNE).select_related("entite"))
    if not regles:
        return 0
    for agent in Agent.objects.filter(statut=Agent.Statut.ACTIF, dernier_contact__isnull=False).select_related("entite"):
        minutes = (maintenant - agent.dernier_contact).total_seconds() / 60
        for regle in regles:
            if regle.s_applique_a(agent) and minutes >= regle.seuil and ouvrir(regle, agent, round(minutes)):
                n += 1
    return n


def executer():
    from . import services
    return {
        "déploiements lancés": services.lancer_deploiements_planifies(),
        "tâches expirées": services.expirer_taches(),
        "alertes « sans contact »": verifier_hors_ligne(),
        "relevés purgés": services.purger_releves(),
    }


REGLES_PAR_DEFAUT = [
    {"nom": "Processeur saturé", "metrique": M.CPU, "seuil": 95, "occurrences": 6},
    {"nom": "Mémoire saturée", "metrique": M.RAM, "seuil": 95, "occurrences": 6},
    {"nom": "Disque presque plein", "metrique": M.DISQUE, "seuil": 90, "occurrences": 1},
    {"nom": "Disque plein", "metrique": M.DISQUE, "seuil": 98, "occurrences": 1,
     "gravite": RegleSupervision.Gravite.CRITIQUE, "creer_ticket": True},
    {"nom": "Antivirus Microsoft Defender arrêté", "metrique": M.SERVICE, "service": "WinDefend", "occurrences": 2,
     "os": "WINDOWS", "gravite": RegleSupervision.Gravite.CRITIQUE, "actif": False},
    {"nom": "Poste sans contact depuis 3 jours", "metrique": M.HORS_LIGNE, "seuil": 3 * 24 * 60, "occurrences": 1},
]
