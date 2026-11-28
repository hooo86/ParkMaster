from datetime import timedelta

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.urls import reverse
from django.utils import timezone

from core.fields import EncryptedTextField
from core.models import Horodate, SequenceNumero


class Famille(models.TextChoices):
    POSTE = "POSTE", "Poste de travail"
    ECRAN = "ECRAN", "Écran"
    IMPRIMANTE = "IMPRIMANTE", "Impression"
    PERIPHERIQUE = "PERIPHERIQUE", "Périphérique"
    RESEAU = "RESEAU", "Équipement réseau"
    SERVEUR = "SERVEUR", "Serveur"
    TELEPHONIE = "TELEPHONIE", "Téléphonie"
    AUTRE = "AUTRE", "Autre"


class CategorieEquipement(models.Model):
    code = models.CharField("code", max_length=30, unique=True)
    libelle = models.CharField("libellé", max_length=100)
    famille = models.CharField("famille", max_length=20, choices=Famille.choices)
    prefixe_inventaire = models.CharField(
        "préfixe d'inventaire", max_length=8, help_text="ex. PC, ECR, SW → PC-2026-00001")
    champs_specifiques = models.JSONField(
        "champs spécifiques", default=list, blank=True,
        help_text='Liste des caractéristiques propres, ex. ["CPU", "RAM", "Disque", "OS"]')

    class Meta:
        verbose_name = "catégorie d'équipement"
        verbose_name_plural = "catégories d'équipement"
        ordering = ["famille", "libelle"]

    def __str__(self):
        return self.libelle


class Marque(models.Model):
    nom = models.CharField("nom", max_length=100, unique=True)

    class Meta:
        ordering = ["nom"]

    def __str__(self):
        return self.nom


class Modele(models.Model):
    marque = models.ForeignKey(Marque, on_delete=models.PROTECT, related_name="modeles")
    categorie = models.ForeignKey(CategorieEquipement, verbose_name="catégorie", on_delete=models.PROTECT)
    reference = models.CharField("référence", max_length=150)
    caracteristiques = models.JSONField("caractéristiques", default=dict, blank=True)

    class Meta:
        verbose_name = "modèle"
        ordering = ["marque__nom", "reference"]
        unique_together = [("marque", "reference")]

    def __str__(self):
        return f"{self.marque} {self.reference}"


class Fournisseur(models.Model):
    nom = models.CharField("nom", max_length=200, unique=True)
    contact = models.CharField("contact", max_length=150, blank=True)
    email = models.EmailField("e-mail", blank=True)
    telephone = models.CharField("téléphone", max_length=50, blank=True)
    adresse = models.CharField("adresse", max_length=300, blank=True)

    class Meta:
        ordering = ["nom"]

    def __str__(self):
        return self.nom


class Equipement(Horodate):
    class Statut(models.TextChoices):
        EN_STOCK = "EN_STOCK", "En stock"
        AFFECTE = "AFFECTE", "Affecté"
        PRETE = "PRETE", "Prêté (provisoire)"
        EN_TRANSIT = "EN_TRANSIT", "En transit"
        EN_REPARATION = "EN_REPARATION", "En réparation"
        EN_PANNE = "EN_PANNE", "En panne"
        REFORME = "REFORME", "Réformé"

    class Etat(models.TextChoices):
        NEUF = "NEUF", "Neuf"
        BON = "BON", "Bon"
        USAGE = "USAGE", "Usagé"
        HS = "HS", "Hors service"

    STATUTS_BLOQUANTS = {Statut.EN_TRANSIT, Statut.REFORME}

    code_inventaire = models.CharField("code inventaire", max_length=40, unique=True, blank=True)
    numero_serie = models.CharField("n° de série", max_length=100, blank=True, db_index=True)
    categorie = models.ForeignKey(CategorieEquipement, verbose_name="catégorie", on_delete=models.PROTECT)
    modele = models.ForeignKey(Modele, verbose_name="modèle", null=True, blank=True, on_delete=models.PROTECT)
    statut = models.CharField("statut", max_length=20, choices=Statut.choices, default=Statut.EN_STOCK, db_index=True)
    etat = models.CharField("état", max_length=10, choices=Etat.choices, default=Etat.BON)
    entite = models.ForeignKey("core.Entite", verbose_name="entité", on_delete=models.PROTECT, related_name="equipements")
    localisation = models.ForeignKey("core.Localisation", null=True, blank=True, on_delete=models.SET_NULL)
    parent = models.ForeignKey(
        "self", verbose_name="rattaché à", null=True, blank=True, on_delete=models.SET_NULL,
        related_name="composants", help_text="ex. écran rattaché à un poste")
    hostname = models.CharField("nom d'hôte", max_length=100, blank=True,
                                help_text="Nom usuel de l'équipement (ex. nom GLPI) ; conservé lors de la fusion avec un poste")
    nom_netbios = models.CharField("nom NetBIOS", max_length=100, blank=True, db_index=True,
                                   help_text="Nom réseau Windows du poste, remonté par l'agent ParcMaster")
    adresse_ip = models.GenericIPAddressField("adresse IP", null=True, blank=True)
    adresse_mac = models.CharField("adresse MAC", max_length=17, blank=True)
    caracteristiques = models.JSONField("caractéristiques", default=dict, blank=True)
    fournisseur = models.ForeignKey(Fournisseur, null=True, blank=True, on_delete=models.SET_NULL)
    reception = models.ForeignKey("operations.ReceptionAchat", null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="equipements")
    date_acquisition = models.DateField("date d'acquisition", null=True, blank=True)
    valeur_acquisition = models.DecimalField("valeur d'acquisition", max_digits=14, decimal_places=2, null=True, blank=True)
    fin_garantie = models.DateField("fin de garantie", null=True, blank=True)
    observations = models.TextField("observations", blank=True)

    class Meta:
        verbose_name = "équipement"
        ordering = ["code_inventaire"]

    def __str__(self):
        desc = str(self.modele) if self.modele else self.categorie.libelle
        return f"{self.code_inventaire} – {desc}"

    def save(self, *args, **kwargs):
        if not self.code_inventaire:
            self.code_inventaire = SequenceNumero.prochain(self.categorie.prefixe_inventaire or "EQ")
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("equipement_detail", args=[self.pk])

    @property
    def affectation_active(self):
        ligne = (self.lignes_affectation.filter(actif=True)
                 .select_related("affectation").first())
        return ligne.affectation if ligne else None

    @property
    def mouvement_en_cours(self):
        ligne = self.lignes_mouvement.filter(en_cours=True).select_related("mouvement").first()
        return ligne.mouvement if ligne else None

    @property
    def garantie_expiree(self):
        return bool(self.fin_garantie and self.fin_garantie < timezone.localdate())

    @property
    def garantie_bientot(self):
        return bool(self.fin_garantie and timezone.localdate() <= self.fin_garantie <= timezone.localdate() + timedelta(days=30))


class HistoriqueEquipement(models.Model):
    class Type(models.TextChoices):
        CREATION = "CREATION", "Création"
        MODIFICATION = "MODIFICATION", "Modification"
        STATUT = "STATUT", "Changement de statut"
        AFFECTATION = "AFFECTATION", "Affectation"
        RESTITUTION = "RESTITUTION", "Restitution"
        MOUVEMENT = "MOUVEMENT", "Mouvement"
        RECEPTION = "RECEPTION", "Réception"
        INTERVENTION = "INTERVENTION", "Intervention"
        REFORME = "REFORME", "Réforme"

    equipement = models.ForeignKey(Equipement, on_delete=models.CASCADE, related_name="historique")
    type_evenement = models.CharField("type", max_length=20, choices=Type.choices)
    description = models.CharField("description", max_length=500)
    donnees_avant = models.JSONField(null=True, blank=True)
    donnees_apres = models.JSONField(null=True, blank=True)
    content_type = models.ForeignKey(ContentType, null=True, blank=True, on_delete=models.SET_NULL)
    object_id = models.PositiveBigIntegerField(null=True, blank=True)
    operation = GenericForeignKey("content_type", "object_id")
    utilisateur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    date = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "historique d'équipement"
        ordering = ["-date"]

    def __str__(self):
        return f"{self.equipement.code_inventaire} – {self.description}"


# ---------------------------------------------------------------------------
# Logiciels et licences
# ---------------------------------------------------------------------------
class Logiciel(models.Model):
    nom = models.CharField("nom", max_length=150)
    editeur = models.CharField("éditeur", max_length=150, blank=True)
    categorie = models.CharField("catégorie", max_length=100, blank=True, help_text="ex. Bureautique, Sécurité, Métier")

    class Meta:
        ordering = ["nom"]
        unique_together = [("nom", "editeur")]

    def __str__(self):
        return f"{self.nom} ({self.editeur})" if self.editeur else self.nom


class InstallationLogiciel(models.Model):
    equipement = models.ForeignKey(Equipement, on_delete=models.CASCADE, related_name="logiciels")
    logiciel = models.ForeignKey(Logiciel, on_delete=models.CASCADE, related_name="installations")
    version = models.CharField("version", max_length=50, blank=True)
    date_installation = models.DateField("date d'installation", null=True, blank=True)

    class Meta:
        verbose_name = "installation de logiciel"
        verbose_name_plural = "installations de logiciels"
        unique_together = [("equipement", "logiciel")]

    def __str__(self):
        return f"{self.logiciel} {self.version} sur {self.equipement.code_inventaire}"


class Licence(Horodate):
    class Type(models.TextChoices):
        PAR_POSTE = "PAR_POSTE", "Par poste"
        PAR_UTILISATEUR = "PAR_UTILISATEUR", "Par utilisateur"
        VOLUME = "VOLUME", "En volume"
        ABONNEMENT = "ABONNEMENT", "Abonnement"

    logiciel = models.ForeignKey(Logiciel, on_delete=models.PROTECT, related_name="licences")
    libelle = models.CharField("libellé", max_length=200, blank=True, help_text="ex. Office 2021 – lot DR Est")
    type = models.CharField("type", max_length=20, choices=Type.choices, default=Type.PAR_POSTE)
    cle = EncryptedTextField("clé de licence", blank=True)
    nb_postes = models.PositiveIntegerField("nombre de postes / utilisateurs", default=1)
    date_debut = models.DateField("date de début", null=True, blank=True)
    date_expiration = models.DateField("date d'expiration", null=True, blank=True)
    fournisseur = models.ForeignKey(Fournisseur, null=True, blank=True, on_delete=models.SET_NULL)
    entite = models.ForeignKey("core.Entite", verbose_name="entité", on_delete=models.PROTECT)
    cout = models.DecimalField("coût", max_digits=14, decimal_places=2, null=True, blank=True)
    observations = models.TextField(blank=True)

    class Meta:
        verbose_name = "licence"
        ordering = ["date_expiration"]

    def __str__(self):
        return self.libelle or str(self.logiciel)

    @property
    def nb_utilises(self):
        return self.attributions.filter(date_retrait__isnull=True).count()

    @property
    def nb_disponibles(self):
        return max(self.nb_postes - self.nb_utilises, 0)

    @property
    def expiree(self):
        return bool(self.date_expiration and self.date_expiration < timezone.localdate())

    @property
    def jours_restants(self):
        if not self.date_expiration:
            return None
        return (self.date_expiration - timezone.localdate()).days


class LicenceAttribution(models.Model):
    licence = models.ForeignKey(Licence, on_delete=models.CASCADE, related_name="attributions")
    equipement = models.ForeignKey(Equipement, null=True, blank=True, on_delete=models.CASCADE, related_name="licences")
    utilisateur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.CASCADE,
                                    related_name="licences")
    date_attribution = models.DateField("attribuée le", default=timezone.localdate)
    date_retrait = models.DateField("retirée le", null=True, blank=True)

    class Meta:
        verbose_name = "attribution de licence"
        verbose_name_plural = "attributions de licences"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(equipement__isnull=False) | models.Q(utilisateur__isnull=False),
                name="licence_attribution_cible"),
        ]

    def __str__(self):
        return f"{self.licence} → {self.equipement or self.utilisateur}"
