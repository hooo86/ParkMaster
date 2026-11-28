from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from .fields import EncryptedTextField


class Horodate(models.Model):
    created_at = models.DateTimeField("créé le", auto_now_add=True)
    updated_at = models.DateTimeField("modifié le", auto_now=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="créé par", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
    )

    class Meta:
        abstract = True

    def save(self, *args, **kwargs):
        if not self.pk and not self.created_by_id:
            from .middleware import utilisateur_courant
            user = utilisateur_courant()
            if user is not None and user.is_authenticated:
                self.created_by = user
        super().save(*args, **kwargs)


# ---------------------------------------------------------------------------
# Organisation DG -> DR -> Unité
# ---------------------------------------------------------------------------
class Entite(Horodate):
    class Type(models.TextChoices):
        DG = "DG", "Direction Générale"
        DR = "DR", "Direction Régionale"
        UNITE = "UNITE", "Unité"
        ANTENNE = "ANTENNE", "Antenne"

    NIVEAUX = {Type.DG: 0, Type.DR: 1, Type.UNITE: 2, Type.ANTENNE: 3}
    # Types de parent admis pour chaque type d'entité
    PARENTS = {Type.DG: {None}, Type.DR: {Type.DG}, Type.UNITE: {Type.DR}, Type.ANTENNE: {Type.UNITE, Type.DR}}

    code = models.CharField("code", max_length=30, unique=True)
    ref_externe = models.CharField("référence externe", max_length=50, blank=True, db_index=True,
                                   help_text="Identifiant dans le système d'origine (ex. code Odoo), pour les réimports")
    nom = models.CharField("nom", max_length=200)
    type = models.CharField("type", max_length=10, choices=Type.choices)
    parent = models.ForeignKey(
        "self", verbose_name="entité parente", null=True, blank=True,
        on_delete=models.PROTECT, related_name="enfants",
    )
    chemin = models.CharField(max_length=500, editable=False, db_index=True, default="")
    responsable = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="responsable", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="entites_dirigees",
    )
    adresse = models.CharField("adresse", max_length=300, blank=True)
    telephone = models.CharField("téléphone", max_length=50, blank=True)
    email = models.EmailField("e-mail", blank=True)
    actif = models.BooleanField("active", default=True)

    class Meta:
        verbose_name = "entité"
        verbose_name_plural = "entités"
        ordering = ["chemin"]

    def __str__(self):
        return f"{self.get_type_display()} – {self.nom}" if self.type in (self.Type.DG, self.Type.DR) else self.nom

    @property
    def libelle_complet(self):
        return " › ".join(e.nom for e in self.ancetres(inclure=True))

    @property
    def niveau(self):
        return self.NIVEAUX.get(self.type, 0)

    def clean(self):
        parent_type = self.parent.type if self.parent else None
        admis = self.PARENTS.get(self.type, {None})
        if parent_type not in admis:
            if self.type == self.Type.DG:
                raise ValidationError({"parent": "Une DG n'a pas d'entité parente."})
            libelles = " ou ".join(self.Type(t).label for t in admis if t)
            raise ValidationError({"parent": f"Le parent d'une {self.get_type_display().lower()} doit être : {libelles}."})
        if self.pk and self.parent and self.parent.chemin.startswith(self.chemin):
            raise ValidationError({"parent": "Une entité ne peut pas être rattachée à l'une de ses sous-entités."})

    def _calcul_chemin(self):
        base = self.parent.chemin if self.parent else "/"
        return f"{base}{self.pk}/"

    @transaction.atomic
    def save(self, *args, **kwargs):
        ancien = None
        if self.pk:
            ancien = Entite.objects.filter(pk=self.pk).values_list("chemin", flat=True).first()
        super().save(*args, **kwargs)
        nouveau = self._calcul_chemin()
        if nouveau != self.chemin:
            self.chemin = nouveau
            Entite.objects.filter(pk=self.pk).update(chemin=nouveau)
            if ancien:
                for e in Entite.objects.filter(chemin__startswith=ancien).exclude(pk=self.pk):
                    Entite.objects.filter(pk=e.pk).update(chemin=nouveau + e.chemin[len(ancien):])

    def descendants(self, inclure=True):
        qs = Entite.objects.filter(chemin__startswith=self.chemin)
        return qs if inclure else qs.exclude(pk=self.pk)

    def ancetres(self, inclure=True):
        ids = [int(i) for i in self.chemin.strip("/").split("/") if i]
        if not inclure and ids:
            ids = ids[:-1]
        par_id = {e.pk: e for e in Entite.objects.filter(pk__in=ids)}
        return [par_id[i] for i in ids if i in par_id]

    def dg(self):
        anc = self.ancetres()
        return anc[0] if anc else self


class Localisation(models.Model):
    entite = models.ForeignKey(Entite, verbose_name="entité", on_delete=models.CASCADE, related_name="localisations")
    libelle = models.CharField("libellé", max_length=150, help_text="ex. Salle serveur, Bureau 12")
    batiment = models.CharField("bâtiment", max_length=100, blank=True)
    etage = models.CharField("étage", max_length=30, blank=True)
    bureau = models.CharField("bureau", max_length=50, blank=True)

    class Meta:
        verbose_name = "localisation"
        ordering = ["entite__chemin", "libelle"]

    def __str__(self):
        details = " / ".join(x for x in [self.batiment, self.etage, self.bureau] if x)
        return f"{self.libelle} ({details})" if details else self.libelle


# ---------------------------------------------------------------------------
# Paramètres, numérotation, pièces jointes, audit
# ---------------------------------------------------------------------------
class Parametre(models.Model):
    """Surcharge en base des paramètres de settings.py (AD_*, SMTP via EMAIL_*, IMAP_*...)."""
    cle = models.CharField("clé", max_length=100, unique=True)
    valeur = EncryptedTextField("valeur", blank=True)
    description = models.CharField("description", max_length=300, blank=True)

    class Meta:
        verbose_name = "paramètre"
        ordering = ["cle"]

    def __str__(self):
        return self.cle

    @classmethod
    def get(cls, cle, defaut=None):
        """Valeur en base si définie, sinon valeur de settings, sinon défaut (avec conversion de type)."""
        valeur_settings = getattr(settings, cle, defaut)
        try:
            p = cls.objects.get(cle=cle)
        except (cls.DoesNotExist, Exception):
            return valeur_settings
        val = p.valeur
        if isinstance(valeur_settings, bool):
            return str(val).strip().lower() in ("1", "true", "oui", "yes", "on")
        if isinstance(valeur_settings, int):
            try:
                return int(val)
            except (TypeError, ValueError):
                return valeur_settings
        return val


class SequenceNumero(models.Model):
    prefixe = models.CharField(max_length=10)
    annee = models.PositiveIntegerField()
    dernier_numero = models.PositiveIntegerField(default=0)

    class Meta:
        unique_together = [("prefixe", "annee")]
        verbose_name = "séquence de numérotation"

    @classmethod
    def prochain(cls, prefixe, chiffres=5):
        """Numérotation continue sans trou, par préfixe et par année : DCH-2026-00001."""
        annee = timezone.localdate().year
        with transaction.atomic():
            seq, _ = cls.objects.select_for_update().get_or_create(prefixe=prefixe, annee=annee)
            seq.dernier_numero += 1
            seq.save(update_fields=["dernier_numero"])
            return f"{prefixe}-{annee}-{seq.dernier_numero:0{chiffres}d}"


def chemin_piece_jointe(instance, filename):
    return f"pieces_jointes/{timezone.now():%Y/%m}/{filename}"


class PieceJointe(models.Model):
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveBigIntegerField()
    objet = GenericForeignKey("content_type", "object_id")
    fichier = models.FileField("fichier", upload_to=chemin_piece_jointe)
    nom = models.CharField("nom", max_length=255)
    taille = models.PositiveBigIntegerField(default=0)
    type_mime = models.CharField(max_length=100, blank=True)
    ajoute_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    date = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "pièce jointe"
        verbose_name_plural = "pièces jointes"
        indexes = [models.Index(fields=["content_type", "object_id"])]

    def __str__(self):
        return self.nom


class JournalAudit(models.Model):
    class Action(models.TextChoices):
        CREATION = "CREATION", "Création"
        MODIFICATION = "MODIFICATION", "Modification"
        SUPPRESSION = "SUPPRESSION", "Suppression"
        CONNEXION = "CONNEXION", "Connexion"
        ECHEC_CONNEXION = "ECHEC_CONNEXION", "Échec de connexion"
        ACTION = "ACTION", "Action métier"

    utilisateur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    action = models.CharField(max_length=20, choices=Action.choices)
    content_type = models.ForeignKey(ContentType, null=True, blank=True, on_delete=models.SET_NULL)
    object_id = models.CharField(max_length=64, blank=True)
    objet_repr = models.CharField("objet", max_length=255, blank=True)
    description = models.CharField(max_length=500, blank=True)
    avant = models.JSONField(null=True, blank=True)
    apres = models.JSONField(null=True, blank=True)
    adresse_ip = models.GenericIPAddressField(null=True, blank=True)
    date = models.DateTimeField(default=timezone.now, db_index=True)

    class Meta:
        verbose_name = "entrée du journal d'audit"
        verbose_name_plural = "journal d'audit"
        ordering = ["-date"]

    def __str__(self):
        return f"{self.date:%d/%m/%Y %H:%M} {self.get_action_display()} {self.objet_repr}"
