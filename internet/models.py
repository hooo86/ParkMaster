"""Connexions internet (lignes, abonnements) et paiements des abonnements."""
import calendar
from datetime import timedelta
from decimal import Decimal

from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from core.fields import EncryptedTextField
from core.models import Horodate


def ajouter_mois(date, mois):
    """Même jour, `mois` mois plus tard (ramené au dernier jour du mois si besoin : 31/01 + 1 → 28/02)."""
    m = date.month - 1 + mois
    annee, mois_cible = date.year + m // 12, m % 12 + 1
    return date.replace(year=annee, month=mois_cible, day=min(date.day, calendar.monthrange(annee, mois_cible)[1]))


class ConnexionInternet(Horodate):
    class Type(models.TextChoices):
        FIBRE = "FIBRE", "Fibre optique (FTTH)"
        ADSL = "ADSL", "ADSL"
        VDSL = "VDSL", "VDSL"
        LTE = "LTE", "4G / LTE"
        LS = "LS", "Liaison spécialisée"
        VSAT = "VSAT", "VSAT (satellite)"
        RADIO = "RADIO", "Faisceau hertzien / radio"
        AUTRE = "AUTRE", "Autre"

    class Statut(models.TextChoices):
        ACTIVE = "ACTIVE", "Active"
        SUSPENDUE = "SUSPENDUE", "Suspendue"
        RESILIEE = "RESILIEE", "Résiliée"

    class Periodicite(models.IntegerChoices):
        MENSUELLE = 1, "Mensuelle"
        BIMESTRIELLE = 2, "Bimestrielle"
        TRIMESTRIELLE = 3, "Trimestrielle"
        SEMESTRIELLE = 6, "Semestrielle"
        ANNUELLE = 12, "Annuelle"

    libelle = models.CharField("libellé", max_length=200, help_text="ex. Fibre DG – bâtiment A")
    operateur = models.ForeignKey("inventaire.Fournisseur", verbose_name="opérateur / fournisseur d'accès",
                                  null=True, blank=True, on_delete=models.SET_NULL, related_name="connexions_internet")
    type = models.CharField("type", max_length=10, choices=Type.choices, default=Type.FIBRE)
    statut = models.CharField("statut", max_length=10, choices=Statut.choices, default=Statut.ACTIVE)
    entite = models.ForeignKey("core.Entite", verbose_name="entité", on_delete=models.PROTECT,
                               related_name="connexions_internet")
    localisation = models.ForeignKey("core.Localisation", verbose_name="emplacement", null=True, blank=True,
                                     on_delete=models.SET_NULL)
    # Identification de la ligne
    numero_telephone = models.CharField("numéro de téléphone", max_length=30, blank=True, db_index=True,
                                        help_text="Numéro de la ligne (fixe ou carte SIM)")
    numero_contrat = models.CharField("n° de contrat / client", max_length=100, blank=True, db_index=True)
    # Paramètres réseau
    adresse_ip = models.GenericIPAddressField("adresse IP", null=True, blank=True)
    ip_fixe = models.BooleanField("IP publique fixe", default=False)
    masque = models.CharField("masque / préfixe", max_length=20, blank=True, help_text="ex. 255.255.255.248 ou /29")
    passerelle = models.GenericIPAddressField("passerelle", null=True, blank=True)
    dns = models.CharField("serveurs DNS", max_length=200, blank=True)
    debit_mbps = models.PositiveIntegerField("débit (Mbit/s)", null=True, blank=True)
    identifiant = models.CharField("identifiant de connexion", max_length=150, blank=True,
                                   help_text="Compte PPPoE ou identifiant de l'espace client")
    mot_de_passe = EncryptedTextField("mot de passe", blank=True, help_text="Stocké chiffré")
    equipement = models.ForeignKey("inventaire.Equipement", verbose_name="modem / routeur", null=True, blank=True,
                                   on_delete=models.SET_NULL, related_name="connexions_internet")
    contact_support = models.CharField("service client de l'opérateur", max_length=150, blank=True)
    # Abonnement
    cout = models.DecimalField("coût de l'abonnement (DA)", max_digits=14, decimal_places=2, null=True, blank=True,
                               help_text="Montant payé à chaque échéance")
    periodicite = models.PositiveSmallIntegerField("périodicité", choices=Periodicite.choices,
                                                   default=Periodicite.MENSUELLE)
    date_mise_service = models.DateField("mise en service", null=True, blank=True)
    date_expiration = models.DateField(
        "date d'expiration", null=True, blank=True, db_index=True,
        help_text="Abonnement payé jusqu'au… Mise à jour automatiquement à chaque paiement.")
    observations = models.TextField(blank=True)

    class Meta:
        verbose_name = "connexion internet"
        verbose_name_plural = "connexions internet"
        ordering = ["date_expiration", "libelle"]

    def __str__(self):
        return self.libelle

    @property
    def jours_restants(self):
        if not self.date_expiration:
            return None
        return (self.date_expiration - timezone.localdate()).days

    @property
    def expiree(self):
        return self.jours_restants is not None and self.jours_restants < 0

    @property
    def cout_mensuel(self):
        if self.cout is None:
            return None
        return (self.cout / self.periodicite).quantize(Decimal("0.01"))

    @property
    def cout_annuel(self):
        if self.cout is None:
            return None
        return self.cout * 12 / self.periodicite

    def periode_suivante(self, date_paiement=None):
        """Période couverte par le prochain paiement : du lendemain de l'expiration (ou du jour du paiement
        si l'abonnement est déjà expiré depuis longtemps ou sans date) jusqu'à la fin de la périodicité."""
        debut = self.date_expiration + timedelta(days=1) if self.date_expiration else (
            date_paiement or timezone.localdate())
        return debut, ajouter_mois(debut, self.periodicite) - timedelta(days=1)


class PaiementAbonnement(Horodate):
    class Mode(models.TextChoices):
        VIREMENT = "VIREMENT", "Virement"
        CHEQUE = "CHEQUE", "Chèque"
        ESPECES = "ESPECES", "Espèces"
        CARTE = "CARTE", "Carte bancaire / CIB / Edahabia"
        PRELEVEMENT = "PRELEVEMENT", "Prélèvement"
        RECHARGE = "RECHARGE", "Recharge / bon"
        AUTRE = "AUTRE", "Autre"

    connexion = models.ForeignKey(ConnexionInternet, on_delete=models.CASCADE, related_name="paiements")
    date_paiement = models.DateField("date du paiement", default=timezone.localdate)
    montant = models.DecimalField("montant (DA)", max_digits=14, decimal_places=2, null=True, blank=True,
                                  help_text="Vide : coût de l'abonnement")
    periode_debut = models.DateField("période du", null=True, blank=True,
                                     help_text="Vide : lendemain de l'expiration actuelle")
    periode_fin = models.DateField("au", null=True, blank=True, help_text="Vide : selon la périodicité")
    mode = models.CharField("mode de paiement", max_length=12, choices=Mode.choices, default=Mode.VIREMENT)
    reference = models.CharField("n° de facture / quittance", max_length=100, blank=True)
    justificatif = models.FileField("justificatif", upload_to="internet/paiements/%Y/", blank=True)
    observations = models.CharField(max_length=300, blank=True)

    class Meta:
        verbose_name = "paiement d'abonnement"
        verbose_name_plural = "paiements d'abonnements"
        ordering = ["-periode_fin", "-date_paiement"]

    def __str__(self):
        return f"{self.connexion} – {self.periode_debut:%d/%m/%Y} au {self.periode_fin:%d/%m/%Y}" if (
            self.periode_debut and self.periode_fin) else f"Paiement {self.connexion}"

    def completer(self):
        """Valeurs par défaut : montant = coût de l'abonnement, période = période suivante."""
        c = self.connexion
        if self.montant is None:
            self.montant = c.cout
        if not self.periode_debut or not self.periode_fin:
            debut, fin = c.periode_suivante(self.date_paiement)
            if self.periode_debut and not self.periode_fin:
                fin = ajouter_mois(self.periode_debut, c.periodicite) - timedelta(days=1)
            self.periode_debut = self.periode_debut or debut
            self.periode_fin = self.periode_fin or fin

    def clean(self):
        if not self.connexion_id and getattr(self, "connexion", None) is None:
            return
        self.completer()
        if self.montant is None:
            raise ValidationError({"montant": "Indiquez le montant (aucun coût n'est défini pour l'abonnement)."})
        if self.montant <= 0:
            raise ValidationError({"montant": "Le montant doit être positif."})
        if self.periode_fin < self.periode_debut:
            raise ValidationError({"periode_fin": "La fin de période précède son début."})

    def save(self, *args, **kwargs):
        self.completer()
        if self.montant is None:
            raise ValidationError("Montant du paiement inconnu.")
        super().save(*args, **kwargs)
        c = self.connexion
        if not c.date_expiration or self.periode_fin > c.date_expiration:
            ConnexionInternet.objects.filter(pk=c.pk).update(date_expiration=self.periode_fin)
            c.date_expiration = self.periode_fin

    def delete(self, *args, **kwargs):
        c, fin, debut = self.connexion, self.periode_fin, self.periode_debut
        resultat = super().delete(*args, **kwargs)
        if c.date_expiration and fin == c.date_expiration:
            # le paiement annulé était le dernier : l'abonnement redevient payé jusqu'au paiement précédent
            reste = c.paiements.aggregate(m=models.Max("periode_fin"))["m"]
            nouvelle = max(reste, debut - timedelta(days=1)) if reste else debut - timedelta(days=1)
            ConnexionInternet.objects.filter(pk=c.pk).update(date_expiration=nouvelle)
            c.date_expiration = nouvelle
        return resultat
