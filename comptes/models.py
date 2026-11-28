from django.contrib.auth.models import AbstractUser
from django.db import models


class Role(models.TextChoices):
    SUPER_ADMIN = "SUPER_ADMIN", "Super administrateur"
    ADMIN_DR = "ADMIN_DR", "Administrateur d'entité"
    TECHNICIEN = "TECHNICIEN", "Technicien"
    GESTIONNAIRE_STOCK = "GESTIONNAIRE_STOCK", "Gestionnaire de stock"
    VALIDEUR = "VALIDEUR", "Valideur"
    UTILISATEUR = "UTILISATEUR", "Utilisateur"


ROLES_GESTION = {Role.SUPER_ADMIN, Role.ADMIN_DR, Role.TECHNICIEN, Role.GESTIONNAIRE_STOCK, Role.VALIDEUR}


class Utilisateur(AbstractUser):
    class Source(models.TextChoices):
        AD = "AD", "Active Directory"
        LOCAL = "LOCAL", "Compte local"

    ad_guid = models.CharField("GUID AD", max_length=64, unique=True, null=True, blank=True)
    compte_ad = models.CharField(
        "compte Active Directory", max_length=150, blank=True, db_index=True,
        help_text="Identifiant AD (sAMAccountName, ex. h.badi) lié à ce compte : la connexion se fait alors avec le "
                  "mot de passe Active Directory. Vide pour un compte AD synchronisé (lié automatiquement).")
    fonction = models.CharField("fonction", max_length=150, blank=True)
    service = models.CharField("service", max_length=150, blank=True)
    telephone = models.CharField("téléphone", max_length=50, blank=True)
    entite = models.ForeignKey(
        "core.Entite", verbose_name="entité", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="utilisateurs",
    )
    source = models.CharField("source", max_length=10, choices=Source.choices, default=Source.LOCAL)
    derniere_synchro = models.DateTimeField("dernière synchro AD", null=True, blank=True)
    preferences = models.JSONField("préférences d'affichage", default=dict, blank=True, editable=False)

    class Meta:
        verbose_name = "utilisateur"
        ordering = ["last_name", "first_name"]

    def __str__(self):
        return self.nom_complet

    @property
    def nom_complet(self):
        nom = f"{self.first_name} {self.last_name}".strip()
        return nom or self.username

    # --- rôles -----------------------------------------------------------
    def codes_roles(self):
        if not hasattr(self, "_codes_roles"):
            self._codes_roles = set(self.roles.values_list("role", flat=True))
            if self.is_superuser:
                self._codes_roles.add(Role.SUPER_ADMIN)
        return self._codes_roles

    def a_role(self, *codes):
        return bool(self.codes_roles() & set(codes))

    @property
    def est_super_admin(self):
        return self.is_superuser or Role.SUPER_ADMIN in self.codes_roles()

    @property
    def est_gestion(self):
        """Accès à l'espace technicien / gestion."""
        return self.is_superuser or bool(self.codes_roles() & ROLES_GESTION)


class UtilisateurRole(models.Model):
    utilisateur = models.ForeignKey(Utilisateur, on_delete=models.CASCADE, related_name="roles")
    role = models.CharField("rôle", max_length=30, choices=Role.choices)
    entite = models.ForeignKey(
        "core.Entite", verbose_name="périmètre", null=True, blank=True, on_delete=models.CASCADE,
        help_text="Entité (et ses sous-entités) sur laquelle s'applique le rôle. Vide = toute l'organisation.",
    )
    depuis_ad = models.BooleanField("attribué par l'AD", default=False)

    class Meta:
        verbose_name = "rôle d'utilisateur"
        verbose_name_plural = "rôles des utilisateurs"
        unique_together = [("utilisateur", "role", "entite")]

    def __str__(self):
        return f"{self.utilisateur} – {self.get_role_display()} ({self.entite or 'toute l’organisation'})"


class MappingGroupeAD(models.Model):
    groupe_ad = models.CharField(
        "groupe AD", max_length=300,
        help_text="Nom (CN) ou DN complet du groupe, ex. GPI-Techniciens ou CN=GPI-Techniciens,OU=Groupes,DC=...",
    )
    role = models.CharField("rôle", max_length=30, choices=Role.choices)
    entite = models.ForeignKey("core.Entite", verbose_name="périmètre", null=True, blank=True, on_delete=models.CASCADE)

    class Meta:
        verbose_name = "correspondance groupe AD → rôle"
        verbose_name_plural = "correspondances groupes AD → rôles"

    def __str__(self):
        return f"{self.groupe_ad} → {self.get_role_display()}"

    def correspond(self, groupes_dn):
        cible = self.groupe_ad.lower()
        for dn in groupes_dn:
            dn_l = dn.lower()
            cn = dn_l.split(",")[0].replace("cn=", "")
            if cible in (dn_l, cn):
                return True
        return False


class GroupeSupport(models.Model):
    nom = models.CharField("nom", max_length=150)
    entite = models.ForeignKey("core.Entite", verbose_name="entité", null=True, blank=True, on_delete=models.SET_NULL)
    email = models.EmailField("e-mail du groupe", blank=True)
    membres = models.ManyToManyField(Utilisateur, verbose_name="membres", blank=True, related_name="groupes_support")

    class Meta:
        verbose_name = "groupe de support"
        verbose_name_plural = "groupes de support"

    def __str__(self):
        return self.nom

    def emails(self):
        if self.email:
            return [self.email]
        return [m.email for m in self.membres.filter(is_active=True) if m.email]
