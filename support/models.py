from datetime import timedelta

from django.conf import settings
from django.db import models
from django.urls import NoReverseMatch, reverse
from django.utils import timezone

from core.models import Horodate, SequenceNumero


class Priorite(models.TextChoices):
    BASSE = "BASSE", "Basse"
    NORMALE = "NORMALE", "Normale"
    HAUTE = "HAUTE", "Haute"
    CRITIQUE = "CRITIQUE", "Critique"


class CategorieTicket(models.Model):
    libelle = models.CharField("libellé", max_length=150)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="enfants")
    groupe_defaut = models.ForeignKey("comptes.GroupeSupport", verbose_name="groupe par défaut",
                                      null=True, blank=True, on_delete=models.SET_NULL)
    mot_cle_email = models.CharField("mot-clé e-mail", max_length=30, blank=True,
                                     help_text="ex. RESEAU : un e-mail avec « [RESEAU] » dans l'objet prend cette catégorie")

    class Meta:
        verbose_name = "catégorie de ticket"
        verbose_name_plural = "catégories de tickets"
        ordering = ["libelle"]

    def __str__(self):
        return f"{self.parent} › {self.libelle}" if self.parent else self.libelle


class SLA(models.Model):
    priorite = models.CharField("priorité", max_length=10, choices=Priorite.choices, unique=True)
    delai_prise_en_charge_min = models.PositiveIntegerField("délai de prise en charge (min)")
    delai_resolution_min = models.PositiveIntegerField("délai de résolution (min)")

    class Meta:
        verbose_name = "SLA"
        verbose_name_plural = "SLA"

    def __str__(self):
        return f"{self.get_priorite_display()} : résolution en {self.delai_resolution_min // 60} h"


class Ticket(Horodate):
    class Statut(models.TextChoices):
        NOUVEAU = "NOUVEAU", "Nouveau"
        ASSIGNE = "ASSIGNE", "Assigné"
        EN_COURS = "EN_COURS", "En cours"
        EN_ATTENTE = "EN_ATTENTE", "En attente (demandeur / tiers)"
        RESOLU = "RESOLU", "Résolu"
        CLOTURE = "CLOTURE", "Clôturé"

    STATUTS_OUVERTS = [Statut.NOUVEAU, Statut.ASSIGNE, Statut.EN_COURS, Statut.EN_ATTENTE]

    class Canal(models.TextChoices):
        PORTAIL = "PORTAIL", "Portail utilisateur"
        EMAIL = "EMAIL", "E-mail"
        TECHNICIEN = "TECHNICIEN", "Saisie technicien"
        TELEPHONE = "TELEPHONE", "Téléphone"
        SYSTEME = "SYSTEME", "Automatique (système)"

    numero = models.CharField("numéro", max_length=30, unique=True, blank=True)
    titre = models.CharField("titre", max_length=250)
    description = models.TextField("description")
    categorie = models.ForeignKey(CategorieTicket, verbose_name="catégorie", null=True, blank=True, on_delete=models.SET_NULL)
    priorite = models.CharField("priorité", max_length=10, choices=Priorite.choices, default=Priorite.NORMALE)
    statut = models.CharField("statut", max_length=15, choices=Statut.choices, default=Statut.NOUVEAU, db_index=True)
    canal = models.CharField("canal", max_length=15, choices=Canal.choices, default=Canal.PORTAIL)
    demandeur = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="demandeur", null=True, blank=True,
                                  on_delete=models.SET_NULL, related_name="tickets_demandes")
    email_demandeur = models.EmailField("e-mail du demandeur", blank=True)
    entite = models.ForeignKey("core.Entite", verbose_name="entité", null=True, blank=True, on_delete=models.SET_NULL)
    equipements = models.ManyToManyField("inventaire.Equipement", verbose_name="équipements concernés", blank=True,
                                         related_name="tickets")
    assigne_a = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="assigné à", null=True, blank=True,
                                  on_delete=models.SET_NULL, related_name="tickets_assignes")
    groupe = models.ForeignKey("comptes.GroupeSupport", verbose_name="groupe", null=True, blank=True,
                               on_delete=models.SET_NULL)
    sla = models.ForeignKey(SLA, null=True, blank=True, on_delete=models.SET_NULL)
    date_echeance = models.DateTimeField("échéance", null=True, blank=True)
    date_premiere_reponse = models.DateTimeField(null=True, blank=True)
    date_resolution = models.DateTimeField(null=True, blank=True)
    date_cloture = models.DateTimeField(null=True, blank=True)
    note_satisfaction = models.PositiveSmallIntegerField("satisfaction (1-5)", null=True, blank=True)
    commentaire_satisfaction = models.CharField(max_length=500, blank=True)
    alerte_sla_envoyee = models.BooleanField(default=False)
    email_message_id = models.CharField(max_length=300, blank=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.numero} – {self.titre}"

    def save(self, *args, **kwargs):
        if not self.numero:
            self.numero = SequenceNumero.prochain("TK", chiffres=5)
        if self.sla_id is None or (self.sla and self.sla.priorite != self.priorite):
            self.sla = SLA.objects.filter(priorite=self.priorite).first()
            if self.sla:
                debut = self.created_at or timezone.now()
                self.date_echeance = debut + timedelta(minutes=self.sla.delai_resolution_min)
        if self.groupe_id is None and self.categorie_id and self.categorie.groupe_defaut_id:
            self.groupe_id = self.categorie.groupe_defaut_id
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        try:
            return reverse("ticket_detail", args=[self.pk])
        except NoReverseMatch:  # espace technicien pas encore en place : lien vers l'administration
            return reverse("admin:support_ticket_change", args=[self.pk])

    @property
    def est_ouvert(self):
        return self.statut in self.STATUTS_OUVERTS

    @property
    def en_retard(self):
        return self.est_ouvert and self.date_echeance and self.date_echeance < timezone.now()

    @property
    def email_contact(self):
        return (self.demandeur.email if self.demandeur and self.demandeur.email else self.email_demandeur)

    @property
    def nom_demandeur(self):
        return str(self.demandeur) if self.demandeur else (self.email_demandeur or "—")


class TicketCommentaire(models.Model):
    class Source(models.TextChoices):
        WEB = "WEB", "Web"
        EMAIL = "EMAIL", "E-mail"
        SYSTEME = "SYSTEME", "Système"

    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="commentaires")
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    auteur_email = models.EmailField(blank=True)
    contenu = models.TextField("message")
    interne = models.BooleanField("note interne", default=False, help_text="Visible uniquement par les techniciens")
    source = models.CharField(max_length=10, choices=Source.choices, default=Source.WEB)
    email = models.ForeignKey("EmailEntrant", null=True, blank=True, on_delete=models.SET_NULL)
    date = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["date"]

    def __str__(self):
        return f"{self.ticket.numero} – {self.date:%d/%m %H:%M}"


class TicketHistorique(models.Model):
    ticket = models.ForeignKey(Ticket, on_delete=models.CASCADE, related_name="historique")
    champ = models.CharField(max_length=50)
    ancienne_valeur = models.CharField(max_length=300, blank=True)
    nouvelle_valeur = models.CharField(max_length=300, blank=True)
    utilisateur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    date = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-date"]


class Intervention(models.Model):
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.SET_NULL, related_name="interventions")
    equipement = models.ForeignKey("inventaire.Equipement", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="interventions")
    technicien = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    date = models.DateTimeField(default=timezone.now)
    description = models.TextField("travaux effectués")
    pieces_remplacees = models.CharField("pièces remplacées", max_length=300, blank=True)
    duree_min = models.PositiveIntegerField("durée (min)", default=0)

    class Meta:
        ordering = ["-date"]

    def __str__(self):
        return f"Intervention {self.date:%d/%m/%Y} – {self.equipement or self.ticket}"


class EmailEntrant(models.Model):
    class Statut(models.TextChoices):
        TRAITE = "TRAITE", "Traité"
        A_QUALIFIER = "A_QUALIFIER", "À qualifier (expéditeur inconnu)"
        IGNORE = "IGNORE", "Ignoré (auto-réponse / spam)"
        ERREUR = "ERREUR", "Erreur"

    message_id = models.CharField(max_length=300, unique=True)
    in_reply_to = models.CharField(max_length=300, blank=True)
    expediteur = models.EmailField()
    nom_expediteur = models.CharField(max_length=200, blank=True)
    objet = models.CharField(max_length=500, blank=True)
    corps = models.TextField(blank=True)
    date_reception = models.DateTimeField(default=timezone.now)
    statut = models.CharField(max_length=15, choices=Statut.choices)
    ticket = models.ForeignKey(Ticket, null=True, blank=True, on_delete=models.SET_NULL, related_name="emails")
    erreur = models.TextField(blank=True)

    class Meta:
        verbose_name = "e-mail entrant"
        verbose_name_plural = "e-mails entrants"
        ordering = ["-date_reception"]

    def __str__(self):
        return f"{self.expediteur} – {self.objet}"
