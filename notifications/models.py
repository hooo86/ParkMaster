from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone


class Evenement(models.TextChoices):
    TICKET_ACCUSE = "TICKET_ACCUSE", "Ticket : accusé de réception au demandeur"
    TICKET_CREE = "TICKET_CREE", "Ticket : nouveau ticket (équipe support)"
    TICKET_ASSIGNE = "TICKET_ASSIGNE", "Ticket : assigné à un technicien"
    TICKET_REPONSE = "TICKET_REPONSE", "Ticket : nouvelle réponse"
    TICKET_RESOLU = "TICKET_RESOLU", "Ticket : résolu"
    SLA_DEPASSE = "SLA_DEPASSE", "Ticket : SLA dépassé"
    VALIDATION_REQUISE = "VALIDATION_REQUISE", "Opération à valider"
    OPERATION_REJETEE = "OPERATION_REJETEE", "Opération rejetée"
    AFFECTATION_ACTIVEE = "AFFECTATION_ACTIVEE", "Affectation : matériel remis"
    PRET_ECHEANCE = "PRET_ECHEANCE", "Prêt : retour bientôt dû"
    PRET_DEPASSE = "PRET_DEPASSE", "Prêt : retour dépassé"
    PRET_ESCALADE = "PRET_ESCALADE", "Prêt : escalade au responsable"
    MOUVEMENT_EXPEDIE = "MOUVEMENT_EXPEDIE", "Mouvement : matériel expédié"
    MOUVEMENT_RECU = "MOUVEMENT_RECU", "Mouvement : matériel reçu"
    MOUVEMENT_ECART = "MOUVEMENT_ECART", "Mouvement : écart à la réception"
    TRANSIT_RETARD = "TRANSIT_RETARD", "Mouvement : transit trop long"
    MOUVEMENT_RETOUR = "MOUVEMENT_RETOUR", "Mouvement provisoire : retour dû"
    LICENCE_EXPIRATION = "LICENCE_EXPIRATION", "Licence : expiration proche"
    GARANTIE_EXPIRATION = "GARANTIE_EXPIRATION", "Garantie : expiration proche"
    INTERNET_ECHEANCE = "INTERNET_ECHEANCE", "Connexion internet : abonnement bientôt expiré"
    INTERNET_EXPIREE = "INTERNET_EXPIREE", "Connexion internet : abonnement expiré"
    EQUIPEMENT_PANNE = "EQUIPEMENT_PANNE", "Équipement passé en panne"
    DEPART_UTILISATEUR = "DEPART_UTILISATEUR", "Départ d'un utilisateur avec du matériel"
    KB_REVISION = "KB_REVISION", "Base de connaissances : article à réviser"
    POSTE_ALERTE = "POSTE_ALERTE", "Supervision : alerte sur un poste"
    POSTE_RETABLI = "POSTE_RETABLI", "Supervision : poste rétabli"


class ModeleNotification(models.Model):
    code_evenement = models.CharField("événement", max_length=30, choices=Evenement.choices, unique=True)
    sujet = models.CharField("sujet", max_length=250,
                             help_text="Syntaxe des gabarits Django, ex. [{{ ticket.numero }}] {{ ticket.titre }}")
    corps = models.TextField("corps du message")
    actif = models.BooleanField("actif", default=True)

    class Meta:
        verbose_name = "modèle d'e-mail"
        verbose_name_plural = "modèles d'e-mails"

    def __str__(self):
        return self.get_code_evenement_display()


class RegleAlerte(models.Model):
    class Code(models.TextChoices):
        PRET = "PRET", "Retours de prêts (affectations provisoires)"
        MOUVEMENT_RETOUR = "MOUVEMENT_RETOUR", "Retours de mouvements provisoires"
        TRANSIT = "TRANSIT", "Matériel en transit trop longtemps"
        LICENCE = "LICENCE", "Expiration des licences"
        GARANTIE = "GARANTIE", "Expiration des garanties"
        INTERNET = "INTERNET", "Expiration des abonnements internet"
        SLA = "SLA", "Dépassement de SLA"
        KB_REVISION = "KB_REVISION", "Révision des articles"

    DEFAUTS = {
        Code.PRET: {"jours_avant": [7, 3, 1], "escalade_apres_jours": 3},
        Code.MOUVEMENT_RETOUR: {"jours_avant": [7, 1]},
        Code.TRANSIT: {"jours_max": 5},
        Code.LICENCE: {"jours_avant": [30, 15, 7]},
        Code.GARANTIE: {"jours_avant": [30, 15, 7]},
        Code.INTERNET: {"jours_avant": [15, 7, 3, 1, 0], "rappel_expiree_jours": 2},
        Code.SLA: {},
        Code.KB_REVISION: {},
    }

    code = models.CharField(max_length=20, choices=Code.choices, unique=True)
    parametres = models.JSONField("paramètres", default=dict, blank=True)
    emails_supplementaires = models.CharField("destinataires supplémentaires", max_length=500, blank=True,
                                              help_text="Adresses séparées par des virgules")
    actif = models.BooleanField(default=True)

    class Meta:
        verbose_name = "règle d'alerte"
        verbose_name_plural = "règles d'alerte"

    def __str__(self):
        return self.get_code_display()

    @classmethod
    def config(cls, code):
        regle = cls.objects.filter(code=code).first()
        params = dict(cls.DEFAUTS.get(code, {}))
        if regle:
            if not regle.actif:
                return None, None
            params.update(regle.parametres or {})
        extras = [e.strip() for e in (regle.emails_supplementaires if regle else "").split(",") if e.strip()]
        return params, extras


class NotificationEnvoi(models.Model):
    class Statut(models.TextChoices):
        ENVOYE = "ENVOYE", "Envoyé"
        ECHEC = "ECHEC", "Échec"

    code_evenement = models.CharField(max_length=30, choices=Evenement.choices)
    destinataire = models.CharField(max_length=254)
    sujet = models.CharField(max_length=300)
    content_type = models.ForeignKey(ContentType, null=True, blank=True, on_delete=models.SET_NULL)
    object_id = models.PositiveBigIntegerField(null=True, blank=True)
    objet = GenericForeignKey("content_type", "object_id")
    cle_dedup = models.CharField(max_length=200, blank=True, db_index=True)
    statut = models.CharField(max_length=10, choices=Statut.choices)
    erreur = models.TextField(blank=True)
    date = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "e-mail envoyé"
        verbose_name_plural = "e-mails envoyés"
        ordering = ["-date"]

    def __str__(self):
        return f"{self.date:%d/%m %H:%M} {self.destinataire} – {self.sujet}"
