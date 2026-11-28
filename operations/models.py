from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey, GenericRelation
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from comptes.models import Role
from core.models import Horodate, SequenceNumero
from inventaire.models import Equipement


class Nature(models.TextChoices):
    DEFINITIVE = "DEFINITIVE", "Définitive"
    PROVISOIRE = "PROVISOIRE", "Provisoire"


# ---------------------------------------------------------------------------
# Validations (circuit configurable) et documents
# ---------------------------------------------------------------------------
class RegleValidation(models.Model):
    class Operation(models.TextChoices):
        AFFECTATION = "AFFECTATION", "Affectation"
        MOUVEMENT = "MOUVEMENT", "Mouvement entre entités"
        REFORME = "REFORME", "Réforme"

    class Portee(models.TextChoices):
        ORIGINE = "ORIGINE", "Entité d'origine (ou concernée)"
        DESTINATION = "DESTINATION", "Entité de destination"
        DG = "DG", "Direction Générale"

    type_operation = models.CharField("opération", max_length=20, choices=Operation.choices)
    ordre = models.PositiveSmallIntegerField("ordre", default=1)
    role = models.CharField("rôle valideur", max_length=30, choices=Role.choices, default=Role.ADMIN_DR)
    portee = models.CharField("portée", max_length=20, choices=Portee.choices, default=Portee.ORIGINE)
    uniquement_provisoire = models.BooleanField("seulement si provisoire", default=False)
    actif = models.BooleanField(default=True)

    class Meta:
        verbose_name = "règle de validation"
        verbose_name_plural = "règles de validation"
        ordering = ["type_operation", "ordre"]

    def __str__(self):
        return f"{self.get_type_operation_display()} – étape {self.ordre} : {self.get_role_display()} ({self.get_portee_display()})"


class Validation(models.Model):
    class Decision(models.TextChoices):
        APPROUVE = "APPROUVE", "Approuvé"
        REJETE = "REJETE", "Rejeté"

    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveBigIntegerField()
    objet = GenericForeignKey("content_type", "object_id")
    etape = models.PositiveSmallIntegerField(default=1)
    regle = models.ForeignKey(RegleValidation, null=True, blank=True, on_delete=models.SET_NULL)
    valideur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    decision = models.CharField(max_length=10, choices=Decision.choices)
    commentaire = models.TextField(blank=True)
    date = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["date"]
        indexes = [models.Index(fields=["content_type", "object_id"])]

    def __str__(self):
        return f"Étape {self.etape} – {self.get_decision_display()} par {self.valideur}"


class ModeleDocument(models.Model):
    type_document = models.CharField("type", max_length=30, unique=True, choices=[])  # choices fixées plus bas
    titre = models.CharField("titre", max_length=200)
    entete = models.TextField("en-tête", blank=True, help_text="Nom de l'organisme, adresse... (une ligne par ligne)")
    mentions = models.TextField("mentions / engagement", blank=True)
    signataires = models.TextField("signataires", blank=True, help_text="Un intitulé par ligne, ex. « Le bénéficiaire »")
    actif = models.BooleanField(default=True)

    class Meta:
        verbose_name = "modèle de document"
        verbose_name_plural = "modèles de documents"

    def __str__(self):
        return self.titre

    def liste_signataires(self):
        return [s.strip() for s in self.signataires.splitlines() if s.strip()]


class Document(models.Model):
    class Type(models.TextChoices):
        DECHARGE = "DECHARGE", "Décharge"
        PV_RECEPTION = "PV_RECEPTION", "PV de réception"
        BON_SORTIE = "BON_SORTIE", "Bon de sortie"
        BON_TRANSFERT = "BON_TRANSFERT", "Bon de transfert"
        PV_RESTITUTION = "PV_RESTITUTION", "PV de restitution"
        PV_REFORME = "PV_REFORME", "PV de réforme"
        FICHE_INTERVENTION = "FICHE_INTERVENTION", "Fiche d'intervention"

    PREFIXES = {
        Type.DECHARGE: "DCH", Type.PV_RECEPTION: "PVR", Type.BON_SORTIE: "BS", Type.BON_TRANSFERT: "BT",
        Type.PV_RESTITUTION: "PVRS", Type.PV_REFORME: "PVRF", Type.FICHE_INTERVENTION: "FI",
    }

    class Signature(models.TextChoices):
        NON_SIGNE = "NON_SIGNE", "Non signé"
        SIGNE = "SIGNE", "Signé (scan joint)"

    numero = models.CharField("numéro", max_length=30, unique=True)
    type = models.CharField("type", max_length=30, choices=Type.choices)
    content_type = models.ForeignKey(ContentType, on_delete=models.PROTECT)
    object_id = models.PositiveBigIntegerField()
    objet = GenericForeignKey("content_type", "object_id")
    fichier_pdf = models.FileField("PDF", upload_to="documents/%Y/")
    fichier_signe = models.FileField("version signée", upload_to="documents/signes/%Y/", null=True, blank=True)
    statut_signature = models.CharField(max_length=10, choices=Signature.choices, default=Signature.NON_SIGNE)
    genere_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    date_generation = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date_generation"]
        indexes = [models.Index(fields=["content_type", "object_id"])]

    def __str__(self):
        return f"{self.numero} – {self.get_type_display()}"


ModeleDocument._meta.get_field("type_document").choices = Document.Type.choices


class OperationMixin(models.Model):
    validations = GenericRelation(Validation)
    documents = GenericRelation(Document)

    class Meta:
        abstract = True


# ---------------------------------------------------------------------------
# Affectations aux utilisateurs
# ---------------------------------------------------------------------------
class Affectation(OperationMixin, Horodate):
    class Statut(models.TextChoices):
        EN_ATTENTE = "EN_ATTENTE", "En attente de validation"
        VALIDEE = "VALIDEE", "Validée"
        ACTIVE = "ACTIVE", "Active (remise effectuée)"
        RESTITUEE = "RESTITUEE", "Restituée"
        ANNULEE = "ANNULEE", "Annulée / rejetée"

    STATUTS_OUVERTS = [Statut.EN_ATTENTE, Statut.VALIDEE, Statut.ACTIVE]

    numero = models.CharField("numéro", max_length=30, unique=True, blank=True)
    type = models.CharField("type", max_length=20, choices=Nature.choices, default=Nature.DEFINITIVE)
    entite = models.ForeignKey("core.Entite", verbose_name="entité", on_delete=models.PROTECT,
                               related_name="affectations",
                               help_text="Entité où se trouve le matériel / du bénéficiaire")
    beneficiaires = models.ManyToManyField(settings.AUTH_USER_MODEL, through="AffectationBeneficiaire",
                                           related_name="affectations", blank=True)
    motif = models.CharField("motif", max_length=300, blank=True)
    date_debut = models.DateField("date de début", default=timezone.localdate)
    date_retour_prevue = models.DateField("date de retour prévue", null=True, blank=True)
    date_fin = models.DateField("date de fin", null=True, blank=True)
    statut = models.CharField("statut", max_length=20, choices=Statut.choices, default=Statut.EN_ATTENTE, db_index=True)
    demandeur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    prolongations = models.PositiveSmallIntegerField(default=0)
    observations = models.TextField(blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(type="PROVISOIRE") | Q(date_retour_prevue__isnull=False),
                name="affectation_provisoire_date_retour"),
        ]

    def __str__(self):
        return f"{self.numero} ({self.get_type_display()})"

    def save(self, *args, **kwargs):
        if not self.numero:
            self.numero = SequenceNumero.prochain("AFF")
        super().save(*args, **kwargs)

    def clean(self):
        if self.type == Nature.PROVISOIRE:
            if not self.date_retour_prevue:
                raise ValidationError({"date_retour_prevue": "Obligatoire pour une affectation provisoire."})
            if self.date_retour_prevue < self.date_debut:
                raise ValidationError({"date_retour_prevue": "Doit être postérieure à la date de début."})

    def get_absolute_url(self):
        return reverse("affectation_detail", args=[self.pk])

    @property
    def en_retard(self):
        return (self.type == Nature.PROVISOIRE and self.statut == self.Statut.ACTIVE
                and self.date_retour_prevue and self.date_retour_prevue < timezone.localdate())

    @property
    def entite_origine(self):
        return self.entite

    entite_destination = None


class AffectationBeneficiaire(models.Model):
    affectation = models.ForeignKey(Affectation, on_delete=models.CASCADE, related_name="lignes_beneficiaires")
    # Si l'utilisateur est supprimé, l'affectation est clôturée et reste dans l'historique avec son nom
    # (voir comptes.signaux.avant_suppression_utilisateur)
    utilisateur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    nom = models.CharField("nom du bénéficiaire", max_length=200, blank=True,
                           help_text="Conservé pour l'historique si le compte est supprimé")
    principal = models.BooleanField("principal", default=False)

    class Meta:
        unique_together = [("affectation", "utilisateur")]
        verbose_name = "bénéficiaire"

    def __str__(self):
        return str(self.utilisateur) if self.utilisateur_id else (self.nom or "Utilisateur supprimé")

    def save(self, *args, **kwargs):
        if self.utilisateur_id and not self.nom:
            self.nom = str(self.utilisateur)[:200]
        super().save(*args, **kwargs)


class AffectationEquipement(models.Model):
    affectation = models.ForeignKey(Affectation, on_delete=models.CASCADE, related_name="lignes")
    equipement = models.ForeignKey(Equipement, on_delete=models.PROTECT, related_name="lignes_affectation")
    etat_remise = models.CharField("état à la remise", max_length=10, choices=Equipement.Etat.choices, blank=True)
    accessoires = models.CharField("accessoires remis", max_length=300, blank=True)
    etat_retour = models.CharField("état au retour", max_length=10, choices=Equipement.Etat.choices, blank=True)
    date_retour_effective = models.DateField("retour effectif", null=True, blank=True)
    reserves = models.CharField("réserves", max_length=300, blank=True)
    actif = models.BooleanField(default=True, help_text="Vrai tant que l'équipement n'est pas restitué")

    class Meta:
        verbose_name = "équipement affecté"
        constraints = [
            models.UniqueConstraint(fields=["equipement"], condition=Q(actif=True),
                                    name="une_affectation_active_par_equipement"),
        ]


# ---------------------------------------------------------------------------
# Mouvements entre entités
# ---------------------------------------------------------------------------
class Mouvement(OperationMixin, Horodate):
    class Type(models.TextChoices):
        DESCENDANT = "DESCENDANT", "Descendant (DG → DR → Unité)"
        REMONTANT = "REMONTANT", "Remontant (Unité → DR → DG)"
        LATERAL = "LATERAL", "Latéral (même niveau)"
        EXTERNE = "EXTERNE", "Externe (fournisseur / réparateur)"

    class Statut(models.TextChoices):
        BROUILLON = "BROUILLON", "Brouillon"
        DEMANDE = "DEMANDE", "Demandé (en validation)"
        VALIDE = "VALIDE", "Validé"
        EN_TRANSIT = "EN_TRANSIT", "En transit"
        RECU = "RECU", "Reçu"
        RECU_AVEC_ECART = "RECU_AVEC_ECART", "Reçu avec écart"
        CLOTURE = "CLOTURE", "Clôturé"
        REJETE = "REJETE", "Rejeté"
        ANNULE = "ANNULE", "Annulé"

    STATUTS_EN_COURS = [Statut.BROUILLON, Statut.DEMANDE, Statut.VALIDE, Statut.EN_TRANSIT]

    numero = models.CharField("numéro", max_length=30, unique=True, blank=True)
    type = models.CharField("type", max_length=20, choices=Type.choices, blank=True)
    nature = models.CharField("nature", max_length=20, choices=Nature.choices, default=Nature.DEFINITIVE)
    entite_origine = models.ForeignKey("core.Entite", verbose_name="entité d'origine", on_delete=models.PROTECT,
                                       related_name="mouvements_sortants")
    entite_destination = models.ForeignKey("core.Entite", verbose_name="entité de destination", null=True, blank=True,
                                           on_delete=models.PROTECT, related_name="mouvements_entrants")
    fournisseur_destination = models.ForeignKey("inventaire.Fournisseur", verbose_name="fournisseur / réparateur",
                                                null=True, blank=True, on_delete=models.PROTECT)
    motif = models.CharField("motif", max_length=300)
    statut = models.CharField("statut", max_length=20, choices=Statut.choices, default=Statut.BROUILLON, db_index=True)
    demandeur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="+")
    date_demande = models.DateTimeField(null=True, blank=True)
    date_expedition = models.DateTimeField(null=True, blank=True)
    date_reception = models.DateTimeField(null=True, blank=True)
    date_retour_prevue = models.DateField("date de retour prévue", null=True, blank=True)
    date_prevue = models.DateField("date de transfert prévue", null=True, blank=True)
    beneficiaire_prevu = models.ForeignKey(
        settings.AUTH_USER_MODEL, verbose_name="prochaine affectation", null=True, blank=True,
        on_delete=models.SET_NULL, related_name="+",
        help_text="Utilisateur de l'entité de destination à qui le matériel sera affecté dès sa réception")
    mouvement_origine = models.ForeignKey("self", verbose_name="mouvement aller", null=True, blank=True,
                                          on_delete=models.SET_NULL, related_name="retours")
    transporteur = models.CharField("transporteur / convoyeur", max_length=150, blank=True)
    receptionnaire = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True,
                                       on_delete=models.SET_NULL, related_name="+")
    observations = models.TextField(blank=True)
    motif_rejet = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=~Q(nature="PROVISOIRE") | Q(date_retour_prevue__isnull=False),
                name="mouvement_provisoire_date_retour"),
        ]

    def __str__(self):
        return f"{self.numero} – {self.entite_origine.nom} → {self.destination_libelle}"

    @property
    def destination_libelle(self):
        if self.type == self.Type.EXTERNE:
            return str(self.fournisseur_destination or "Externe")
        return self.entite_destination.nom if self.entite_destination else "?"

    def calcul_type(self):
        if self.fournisseur_destination_id and not self.entite_destination_id:
            return self.Type.EXTERNE
        if not self.entite_destination_id:
            return self.type or self.Type.LATERAL
        o, d = self.entite_origine.niveau, self.entite_destination.niveau
        if d > o:
            return self.Type.DESCENDANT
        if d < o:
            return self.Type.REMONTANT
        return self.Type.LATERAL

    def clean(self):
        if not self.entite_destination_id and not self.fournisseur_destination_id:
            raise ValidationError("Indiquez une entité de destination ou un fournisseur (mouvement externe).")
        if self.entite_destination_id and self.entite_destination_id == self.entite_origine_id:
            raise ValidationError({"entite_destination": "La destination doit être différente de l'origine."})
        if self.nature == Nature.PROVISOIRE and not self.date_retour_prevue:
            raise ValidationError({"date_retour_prevue": "Obligatoire pour un mouvement provisoire."})

    def save(self, *args, **kwargs):
        if not self.numero:
            self.numero = SequenceNumero.prochain("MVT")
        self.type = self.calcul_type()
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("mouvement_detail", args=[self.pk])

    @property
    def en_retard_retour(self):
        return (self.nature == Nature.PROVISOIRE and self.date_retour_prevue
                and self.date_retour_prevue < timezone.localdate()
                and self.statut in (self.Statut.RECU, self.Statut.RECU_AVEC_ECART, self.Statut.CLOTURE)
                and not self.retours.exclude(statut__in=[self.Statut.ANNULE, self.Statut.REJETE]).exists())


class MouvementLigne(models.Model):
    class Resultat(models.TextChoices):
        CONFORME = "CONFORME", "Conforme"
        MANQUANT = "MANQUANT", "Manquant"
        ENDOMMAGE = "ENDOMMAGE", "Endommagé"

    mouvement = models.ForeignKey(Mouvement, on_delete=models.CASCADE, related_name="lignes")
    equipement = models.ForeignKey(Equipement, on_delete=models.PROTECT, related_name="lignes_mouvement")
    etat_depart = models.CharField("état au départ", max_length=10, choices=Equipement.Etat.choices, blank=True)
    etat_reception = models.CharField("état à la réception", max_length=10, choices=Equipement.Etat.choices, blank=True)
    resultat_reception = models.CharField("résultat", max_length=10, choices=Resultat.choices, blank=True)
    ticket_litige = models.ForeignKey("support.Ticket", null=True, blank=True, on_delete=models.SET_NULL)
    observation = models.CharField(max_length=300, blank=True)
    en_cours = models.BooleanField(default=True)

    class Meta:
        verbose_name = "ligne de mouvement"
        constraints = [
            models.UniqueConstraint(fields=["equipement"], condition=Q(en_cours=True),
                                    name="un_mouvement_en_cours_par_equipement"),
        ]


# ---------------------------------------------------------------------------
# Réception d'achats et réforme
# ---------------------------------------------------------------------------
class ReceptionAchat(OperationMixin, Horodate):
    class Statut(models.TextChoices):
        BROUILLON = "BROUILLON", "Brouillon"
        VALIDEE = "VALIDEE", "Validée (matériel inventorié)"

    numero = models.CharField("numéro", max_length=30, unique=True, blank=True)
    fournisseur = models.ForeignKey("inventaire.Fournisseur", on_delete=models.PROTECT)
    num_bon_commande = models.CharField("n° bon de commande", max_length=60, blank=True)
    num_facture = models.CharField("n° facture / BL", max_length=60, blank=True)
    date_reception = models.DateField("date de réception", default=timezone.localdate)
    entite = models.ForeignKey("core.Entite", verbose_name="entité de réception", on_delete=models.PROTECT)
    statut = models.CharField(max_length=20, choices=Statut.choices, default=Statut.BROUILLON)
    receptionne_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                        related_name="+")
    observations = models.TextField(blank=True)

    class Meta:
        verbose_name = "réception d'achat"
        verbose_name_plural = "réceptions d'achats"
        ordering = ["-date_reception"]

    def __str__(self):
        return f"{self.numero} – {self.fournisseur}"

    def save(self, *args, **kwargs):
        if not self.numero:
            self.numero = SequenceNumero.prochain("REC")
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("reception_detail", args=[self.pk])


class ReceptionLigne(models.Model):
    reception = models.ForeignKey(ReceptionAchat, on_delete=models.CASCADE, related_name="lignes")
    categorie = models.ForeignKey("inventaire.CategorieEquipement", on_delete=models.PROTECT)
    modele = models.ForeignKey("inventaire.Modele", null=True, blank=True, on_delete=models.PROTECT)
    quantite_attendue = models.PositiveIntegerField("qté attendue", default=1)
    quantite_recue = models.PositiveIntegerField("qté reçue", default=1)
    conforme = models.BooleanField(default=True)
    numeros_serie = models.TextField("n° de série", blank=True, help_text="Un numéro par ligne")
    valeur_unitaire = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    fin_garantie = models.DateField(null=True, blank=True)

    class Meta:
        verbose_name = "ligne de réception"

    def liste_series(self):
        return [s.strip() for s in self.numeros_serie.splitlines() if s.strip()]


class Reforme(OperationMixin, Horodate):
    class Sort(models.TextChoices):
        DESTRUCTION = "DESTRUCTION", "Destruction / recyclage"
        DON = "DON", "Don"
        VENTE = "VENTE", "Vente"
        STOCKAGE = "STOCKAGE", "Stockage (pièces détachées)"

    class Statut(models.TextChoices):
        BROUILLON = "BROUILLON", "Brouillon"
        DEMANDE = "DEMANDE", "En validation"
        VALIDEE = "VALIDEE", "Validée"
        REJETEE = "REJETEE", "Rejetée"

    numero = models.CharField("numéro", max_length=30, unique=True, blank=True)
    entite = models.ForeignKey("core.Entite", verbose_name="entité", on_delete=models.PROTECT)
    date = models.DateField(default=timezone.localdate)
    motif = models.CharField("motif", max_length=300)
    membres_commission = models.TextField("membres de la commission", blank=True)
    sort_final = models.CharField("sort final", max_length=20, choices=Sort.choices, default=Sort.DESTRUCTION)
    statut = models.CharField(max_length=20, choices=Statut.choices, default=Statut.BROUILLON)
    equipements = models.ManyToManyField(Equipement, through="ReformeEquipement", related_name="reformes")

    class Meta:
        ordering = ["-date"]

    def __str__(self):
        return f"{self.numero} – {self.motif}"

    def save(self, *args, **kwargs):
        if not self.numero:
            self.numero = SequenceNumero.prochain("REF")
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("reforme_detail", args=[self.pk])

    @property
    def entite_origine(self):
        return self.entite

    entite_destination = None
    nature = Nature.DEFINITIVE


class ReformeEquipement(models.Model):
    reforme = models.ForeignKey(Reforme, on_delete=models.CASCADE, related_name="lignes")
    equipement = models.ForeignKey(Equipement, on_delete=models.PROTECT)
    valeur_residuelle = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)

    class Meta:
        unique_together = [("reforme", "equipement")]
