"""Envoi des notifications e-mail (SMTP) à partir de modèles modifiables."""
import logging

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.mail import EmailMessage, get_connection
from django.core.validators import validate_email
from django.core.exceptions import ValidationError
from django.db import transaction
from django.db.models import Q
from django.template import Context, Template

from core.models import Parametre
from .defaults import MODELES_PAR_DEFAUT
from .models import ModeleNotification, NotificationEnvoi

log = logging.getLogger("parcinfo.notifications")


def connexion_smtp():
    backend = Parametre.get("EMAIL_BACKEND", settings.EMAIL_BACKEND)
    return get_connection(
        backend=backend,
        host=Parametre.get("EMAIL_HOST"),
        port=Parametre.get("EMAIL_PORT"),
        username=Parametre.get("EMAIL_HOST_USER"),
        password=Parametre.get("EMAIL_HOST_PASSWORD"),
        use_tls=Parametre.get("EMAIL_USE_TLS"),
        use_ssl=Parametre.get("EMAIL_USE_SSL"),
        timeout=settings.EMAIL_TIMEOUT,
    )


def _emails_valides(destinataires):
    vus, resultat = set(), []
    for d in destinataires or []:
        email = getattr(d, "email", d)
        if not email:
            continue
        email = str(email).strip()
        try:
            validate_email(email)
        except ValidationError:
            continue
        if email.lower() not in vus:
            vus.add(email.lower())
            resultat.append(email)
    return resultat


def rendre(code, contexte):
    modele = ModeleNotification.objects.filter(code_evenement=code).first()
    if modele and not modele.actif:
        return None, None
    if modele:
        sujet_tpl, corps_tpl = modele.sujet, modele.corps
    else:
        sujet_tpl, corps_tpl = MODELES_PAR_DEFAUT[code]
    ctx = {"app_nom": settings.APP_NOM, "app_url": settings.APP_URL.rstrip("/"), **(contexte or {})}
    sujet = Template(sujet_tpl).render(Context(ctx, autoescape=False))
    corps = Template(corps_tpl).render(Context(ctx, autoescape=False))
    return " ".join(sujet.split()), corps.strip() + f"\n\n--\n{settings.APP_NOM} – message automatique.\n"


def notifier(code, destinataires, contexte=None, objet=None, cle_dedup="", pieces_jointes=None, immediat=False):
    """Envoie la notification `code` à chaque destinataire (utilisateurs ou adresses).

    - `cle_dedup` : n'envoie pas deux fois la même alerte au même destinataire.
    - l'envoi a lieu après validation de la transaction en cours.
    """
    emails = _emails_valides(destinataires)
    if not emails:
        return 0
    sujet, corps = rendre(code, contexte)
    if sujet is None:
        return 0
    ct = ContentType.objects.get_for_model(objet) if objet is not None else None
    oid = objet.pk if objet is not None else None

    if cle_dedup:
        deja = set(NotificationEnvoi.objects.filter(cle_dedup=cle_dedup, statut=NotificationEnvoi.Statut.ENVOYE)
                   .values_list("destinataire", flat=True))
        emails = [e for e in emails if e not in deja]
        if not emails:
            return 0

    fichiers = []
    for pj in pieces_jointes or []:
        try:
            pj.open("rb")
            fichiers.append((pj.name.rsplit("/", 1)[-1], pj.read(), "application/pdf"))
            pj.close()
        except Exception:  # fichier absent : on envoie sans la pièce jointe
            pass

    def _envoyer():
        try:
            connexion = connexion_smtp()
        except Exception as exc:
            for e in emails:
                NotificationEnvoi.objects.create(code_evenement=code, destinataire=e, sujet=sujet[:300],
                                                 content_type=ct, object_id=oid, cle_dedup=cle_dedup,
                                                 statut=NotificationEnvoi.Statut.ECHEC, erreur=str(exc))
            return
        for e in emails:
            msg = EmailMessage(
                subject=sujet, body=corps, from_email=Parametre.get("DEFAULT_FROM_EMAIL"), to=[e],
                reply_to=[Parametre.get("SUPPORT_EMAIL")], connection=connexion,
                headers={"Auto-Submitted": "auto-generated", "X-ParcInfo-Evenement": code},
            )
            for f in fichiers:
                msg.attach(*f)
            statut, erreur = NotificationEnvoi.Statut.ENVOYE, ""
            try:
                msg.send(fail_silently=False)
            except Exception as exc:
                statut, erreur = NotificationEnvoi.Statut.ECHEC, str(exc)
                log.warning("Échec d'envoi à %s : %s", e, exc)
            NotificationEnvoi.objects.create(code_evenement=code, destinataire=e, sujet=sujet[:300],
                                             content_type=ct, object_id=oid, cle_dedup=cle_dedup,
                                             statut=statut, erreur=erreur)

    if immediat:
        _envoyer()
    else:
        transaction.on_commit(_envoyer)
    return len(emails)


# ---------------------------------------------------------------------------
# Choix des destinataires
# ---------------------------------------------------------------------------
def utilisateurs_avec_role(roles, entite=None):
    """Utilisateurs actifs ayant l'un des rôles avec un périmètre couvrant `entite`."""
    from comptes.models import Utilisateur
    filtre_entite = Q(roles__entite__isnull=True)
    if entite is not None:
        ancetres = [int(i) for i in entite.chemin.strip("/").split("/") if i]
        filtre_entite |= Q(roles__entite__in=ancetres)
    return Utilisateur.objects.filter(Q(is_active=True) & Q(roles__role__in=roles) & filtre_entite).distinct()


def destinataires_gestion(entite, roles=None, avec_email_entite=True):
    from comptes.models import Role
    roles = roles or [Role.ADMIN_DR, Role.GESTIONNAIRE_STOCK]
    dest = list(utilisateurs_avec_role(roles, entite))
    if avec_email_entite and entite is not None and entite.email:
        dest.append(entite.email)
    return dest
