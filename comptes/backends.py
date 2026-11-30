"""Authentification Active Directory (repli sur les comptes locaux via ModelBackend).

- Compte synchronisé depuis l'AD (source AD) : mot de passe AD.
- Compte local lié à un compte AD (champ « compte Active Directory ») : mot de passe AD de ce compte ;
  on peut saisir l'identifiant local ou l'identifiant AD. Le mot de passe local éventuel reste un secours
  (ModelBackend, essayé ensuite).
- Compte local non lié : mot de passe local uniquement.
"""
from django.contrib.auth.backends import ModelBackend
from django.db.models import Q

from core.models import Parametre
from .models import Utilisateur


class ActiveDirectoryBackend(ModelBackend):
    def authenticate(self, request, username=None, password=None, **kwargs):
        if not username or not password or not Parametre.get("AD_ENABLED"):
            return None
        saisi = username.split("\\")[-1].split("@")[0].strip()
        lie = (Utilisateur.objects.filter(~Q(compte_ad=""), Q(username__iexact=saisi) | Q(compte_ad__iexact=saisi))
               .first())
        if lie is not None:
            from .ad import verifier_mot_de_passe
            try:
                ok = verifier_mot_de_passe(lie.compte_ad, password)
            except Exception:  # noqa: BLE001 – AD injoignable : le mot de passe local (s'il existe) prend le relais
                return None
            return lie if ok and self.user_can_authenticate(lie) else None
        # Les comptes locaux non liés (ex. administrateur de secours) restent gérés par ModelBackend
        local = Utilisateur.objects.filter(username__iexact=saisi, source=Utilisateur.Source.LOCAL).first()
        if local is not None and local.has_usable_password():
            return None
        from .ad import authentifier
        try:
            user = authentifier(username, password)
        except Exception:  # noqa: BLE001
            return None
        if user is not None and self.user_can_authenticate(user):
            return user
        return None


class RolePermissionBackend:
    """Droits de l'administration déduits des rôles ParcMaster (aucune permission Django à gérer à la main).

    Le périmètre (entités visibles) est appliqué séparément par les écrans d'administration.
    """
    from .models import Role as _R
    TOUT = {"view", "add", "change", "delete"}
    LECTURE = {"view"}
    SAISIE = {"view", "add", "change"}
    MATRICE = {
        _R.ADMIN_DR: {"inventaire": TOUT, "operations": TOUT, "support": TOUT, "kb": TOUT, "postes": SAISIE,
                      "internet": TOUT, "core": LECTURE, "comptes": LECTURE},
        _R.TECHNICIEN: {"inventaire": SAISIE, "support": SAISIE, "kb": SAISIE, "operations": {"view", "add"},
                        "postes": SAISIE, "internet": LECTURE, "core": LECTURE},
        _R.GESTIONNAIRE_STOCK: {"inventaire": SAISIE, "operations": SAISIE, "support": LECTURE, "internet": SAISIE,
                                "core": LECTURE},
        _R.VALIDEUR: {"inventaire": LECTURE, "operations": LECTURE, "internet": LECTURE, "core": LECTURE},
    }
    # Réglages sensibles réservés aux super-administrateurs, quel que soit le rôle
    RESERVES = {"core.parametre", "core.journalaudit", "comptes.mappinggroupead", "notifications"}

    def authenticate(self, request, **kwargs):
        return None

    def _actions(self, user, app_label):
        actions = set()
        for role in user.codes_roles():
            actions |= self.MATRICE.get(role, {}).get(app_label, set())
        return actions

    def has_perm(self, user, perm, obj=None):
        if not user.is_active or not user.is_authenticated:
            return False
        if user.est_super_admin:
            return True
        try:
            app_label, codename = perm.split(".", 1)
            action, modele = codename.split("_", 1)
        except ValueError:
            return False
        if app_label in self.RESERVES or f"{app_label}.{modele}" in self.RESERVES:
            return False
        return action in self._actions(user, app_label)

    def has_module_perms(self, user, app_label):
        if not user.is_active or not user.is_authenticated:
            return False
        return user.est_super_admin or (app_label not in self.RESERVES and bool(self._actions(user, app_label)))
