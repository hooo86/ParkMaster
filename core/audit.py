"""Journal d'audit automatique : qui a modifié quoi, quand, depuis quelle adresse."""
import datetime
import decimal
import uuid

from django.apps import apps
from django.contrib.auth.signals import user_logged_in, user_login_failed
from django.contrib.contenttypes.models import ContentType
from django.db.models.signals import post_delete, post_save, pre_save

from .middleware import ip_courante, utilisateur_courant

MODELES_AUDITES = [
    "core.Entite", "core.Localisation", "core.Parametre", "comptes.Utilisateur", "comptes.UtilisateurRole",
    "comptes.MappingGroupeAD", "comptes.GroupeSupport", "inventaire.Equipement", "inventaire.Licence",
    "inventaire.CategorieEquipement", "inventaire.Modele", "inventaire.Fournisseur",
    "operations.Affectation", "operations.Mouvement", "operations.ReceptionAchat", "operations.Reforme",
    "operations.RegleValidation", "operations.ModeleDocument", "support.Ticket", "support.SLA",
    "support.CategorieTicket", "kb.KbArticle", "notifications.ModeleNotification", "notifications.RegleAlerte",
    "postes.Agent", "postes.Paquet", "postes.Deploiement", "postes.Tache", "postes.RegleSupervision",
    "internet.ConnexionInternet", "internet.PaiementAbonnement",
]
CHAMPS_MASQUES = {"password", "cle", "valeur", "mot_de_passe", "last_login", "updated_at", "created_at", "chemin", "jeton_hash",
                  "preferences", "inventaire", "dernier_contact", "cpu", "ram", "disque", "date_inventaire",
                  "derniere_synchro"}


def _serialiser(v):
    if isinstance(v, (datetime.date, datetime.datetime, decimal.Decimal, uuid.UUID)):
        return str(v)
    if isinstance(v, (list, dict, str, int, float, bool)) or v is None:
        return v
    return str(v)


def instantane(instance):
    data = {}
    for f in instance._meta.concrete_fields:
        if f.name in CHAMPS_MASQUES:
            if f.name in ("password", "cle", "valeur", "mot_de_passe"):
                data[f.name] = "***"
            continue
        data[f.name] = _serialiser(getattr(instance, f.attname))
    return data


def _utilisateur():
    u = utilisateur_courant()
    return u if (u is not None and getattr(u, "is_authenticated", False)) else None


def _libelle(instance):
    """Libellé de l'objet ; un objet lié déjà supprimé (suppression en cascade) ne doit pas bloquer le journal."""
    try:
        return str(instance)[:255]
    except Exception:  # noqa: BLE001
        return f"{instance._meta.verbose_name} n° {instance.pk}"[:255]


def _journal(action, instance, avant=None, apres=None, description=""):
    from .models import JournalAudit
    JournalAudit.objects.create(
        utilisateur=_utilisateur(), action=action,
        content_type=ContentType.objects.get_for_model(instance.__class__),
        object_id=str(instance.pk), objet_repr=_libelle(instance), avant=avant, apres=apres,
        adresse_ip=ip_courante(), description=description[:500])


def _pre_save(sender, instance, **kwargs):
    if instance.pk:
        ancien = sender.objects.filter(pk=instance.pk).first()
        instance._audit_avant = instantane(ancien) if ancien else None
    else:
        instance._audit_avant = None


def _post_save(sender, instance, created, raw=False, **kwargs):
    if raw:
        return
    from .models import JournalAudit
    apres = instantane(instance)
    if created:
        _journal(JournalAudit.Action.CREATION, instance, None, apres)
        return
    avant = getattr(instance, "_audit_avant", None) or {}
    diff_avant = {k: v for k, v in avant.items() if apres.get(k) != v}
    if diff_avant:
        _journal(JournalAudit.Action.MODIFICATION, instance, diff_avant, {k: apres.get(k) for k in diff_avant})


def _post_delete(sender, instance, **kwargs):
    from .models import JournalAudit
    _journal(JournalAudit.Action.SUPPRESSION, instance, instantane(instance), None)


def _connexion(sender, request, user, **kwargs):
    from .middleware import ip_de_requete
    from .models import JournalAudit
    JournalAudit.objects.create(utilisateur=user, action=JournalAudit.Action.CONNEXION, objet_repr=str(user),
                                adresse_ip=ip_de_requete(request) if request else None)


def _echec(sender, credentials, request=None, **kwargs):
    from .middleware import ip_de_requete
    from .models import JournalAudit
    JournalAudit.objects.create(action=JournalAudit.Action.ECHEC_CONNEXION,
                                objet_repr=str(credentials.get("username", ""))[:255],
                                adresse_ip=ip_de_requete(request) if request else None)


# Toutes les données métier sont auditées (historique « qui a modifié quoi » sur chaque fiche),
# sauf les tables techniques ou volumineuses alimentées automatiquement.
APPS_AUDITEES = ["core", "comptes", "inventaire", "operations", "support", "kb", "notifications", "postes"]
NON_AUDITES = {"core.journalaudit", "core.sequencenumero", "core.piecejointe", "inventaire.historiqueequipement",
               "notifications.notificationenvoi", "postes.releve", "postes.logicieldetecte",
               "support.tickethistorique", "support.emailentrant", "kb.kbarticleversion"}


def modeles_audites():
    res = []
    for app in APPS_AUDITEES:
        for m in apps.get_app_config(app).get_models():
            if m._meta.label_lower not in NON_AUDITES and not m._meta.auto_created:
                res.append(m)
    return res


def connecter():
    for modele in modeles_audites():
        label = modele._meta.label
        pre_save.connect(_pre_save, sender=modele, dispatch_uid=f"audit-pre-{label}")
        post_save.connect(_post_save, sender=modele, dispatch_uid=f"audit-post-{label}")
        post_delete.connect(_post_delete, sender=modele, dispatch_uid=f"audit-del-{label}")
    user_logged_in.connect(_connexion, dispatch_uid="audit-login")
    user_login_failed.connect(_echec, dispatch_uid="audit-login-failed")
