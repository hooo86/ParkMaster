"""Groupes standard : un groupe Django par rôle ParcMaster, avec les droits de ce rôle.

Les rôles (avec leur périmètre d'entités) restent la référence ; les groupes en sont le reflet :
l'appartenance est mise à jour automatiquement quand un rôle est attribué ou retiré.
"""
from .models import Role

GROUPES = {
    Role.SUPER_ADMIN: "Super administrateurs",
    Role.ADMIN_DR: "Administrateurs d'entité",
    Role.TECHNICIEN: "Techniciens",
    Role.GESTIONNAIRE_STOCK: "Gestionnaires de stock",
    Role.VALIDEUR: "Valideurs",
    Role.UTILISATEUR: "Utilisateurs",
}


def permissions_du_role(role):
    from django.contrib.auth.models import Permission
    from .backends import RolePermissionBackend as B
    qs = Permission.objects.select_related("content_type")
    if role == Role.SUPER_ADMIN:
        return list(qs)
    res = []
    for app_label, actions in B.MATRICE.get(role, {}).items():
        if app_label in B.RESERVES:
            continue
        for p in qs.filter(content_type__app_label=app_label):
            action, _, modele = p.codename.partition("_")
            if action in actions and f"{app_label}.{modele}" not in B.RESERVES:
                res.append(p)
    return res


def creer_groupes(**kwargs):
    """Crée / met à jour les groupes standard et leurs droits, puis aligne les membres sur les rôles."""
    from django.contrib.auth.models import Group
    from .models import Utilisateur
    for role, nom in GROUPES.items():
        g, _ = Group.objects.get_or_create(name=nom)
        g.permissions.set(permissions_du_role(role))
    for u in Utilisateur.objects.prefetch_related("roles", "groups"):
        synchroniser_groupes(u)


def synchroniser_groupes(utilisateur):
    from django.contrib.auth.models import Group
    attendus = {GROUPES[r] for r in utilisateur.roles.values_list("role", flat=True) if r in GROUPES}
    if utilisateur.is_superuser:
        attendus.add(GROUPES[Role.SUPER_ADMIN])
    geres = set(GROUPES.values())
    actuels = {g.name for g in utilisateur.groups.all()}
    a_retirer = (actuels & geres) - attendus
    a_ajouter = attendus - actuels
    if a_retirer:
        utilisateur.groups.remove(*Group.objects.filter(name__in=a_retirer))
    if a_ajouter:
        utilisateur.groups.add(*Group.objects.filter(name__in=a_ajouter))
