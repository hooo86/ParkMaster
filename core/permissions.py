"""Gestion du périmètre (DG / DR / Unité) et des droits par rôle."""
from functools import wraps

from django.contrib.auth.mixins import AccessMixin
from django.core.exceptions import PermissionDenied
from django.db.models import Q

from comptes.models import Role
from .models import Entite


def entites_perimetre(user, roles=None):
    """Entités visibles par l'utilisateur pour les rôles donnés (QuerySet). None = tout."""
    if not user.is_authenticated:
        return Entite.objects.none()
    if user.est_super_admin:
        return Entite.objects.all()
    qs_roles = user.roles.exclude(role=Role.UTILISATEUR)
    if roles:
        qs_roles = qs_roles.filter(role__in=roles)
    filtre = Q(pk__in=[])
    for ur in qs_roles.select_related("entite"):
        if ur.entite is None:
            return Entite.objects.all()
        filtre |= Q(chemin__startswith=ur.entite.chemin)
    return Entite.objects.filter(filtre)


def peut_gerer_entite(user, entite, roles=None):
    if entite is None:
        return user.est_super_admin
    return entites_perimetre(user, roles).filter(pk=entite.pk).exists()


def filtrer_perimetre(qs, user, champ="entite", roles=None):
    """Restreint un QuerySet aux objets dont `champ` est dans le périmètre."""
    if user.est_super_admin:
        return qs
    return qs.filter(**{f"{champ}__in": entites_perimetre(user, roles)})


def gestion_requise(view):
    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if not request.user.is_authenticated:
            from django.contrib.auth.views import redirect_to_login
            return redirect_to_login(request.get_full_path())
        if not request.user.est_gestion:
            raise PermissionDenied("Accès réservé aux équipes informatiques.")
        return view(request, *args, **kwargs)
    return wrapper


def roles_requis(*roles):
    def deco(view):
        @wraps(view)
        def wrapper(request, *args, **kwargs):
            if not request.user.is_authenticated:
                from django.contrib.auth.views import redirect_to_login
                return redirect_to_login(request.get_full_path())
            if not (request.user.est_super_admin or request.user.a_role(*roles)):
                raise PermissionDenied("Vous n'avez pas le rôle requis pour cette action.")
            return view(request, *args, **kwargs)
        return wrapper
    return deco


class GestionRequiseMixin(AccessMixin):
    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return self.handle_no_permission()
        if not request.user.est_gestion:
            raise PermissionDenied("Accès réservé aux équipes informatiques.")
        return super().dispatch(request, *args, **kwargs)


ROLES_INVENTAIRE = [Role.ADMIN_DR, Role.TECHNICIEN, Role.GESTIONNAIRE_STOCK]
ROLES_VALIDATION = [Role.ADMIN_DR, Role.VALIDEUR]
