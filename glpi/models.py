"""Import des données d'un serveur GLPI (API REST) : historique des imports et correspondances d'identifiants."""
from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.db import models
from django.utils import timezone


class ImportGlpi(models.Model):
    class Statut(models.TextChoices):
        EN_ATTENTE = "EN_ATTENTE", "En attente"
        EN_COURS = "EN_COURS", "En cours"
        TERMINE = "TERMINE", "Terminé"
        ECHEC = "ECHEC", "Échec"

    statut = models.CharField(max_length=12, choices=Statut.choices, default=Statut.EN_ATTENTE)
    simulation = models.BooleanField("simulation (aucune écriture)", default=False)
    options = models.JSONField(default=dict, blank=True)
    compteurs = models.JSONField(default=dict, blank=True)
    journal = models.TextField(blank=True)
    lance_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    date_creation = models.DateTimeField(default=timezone.now)
    date_debut = models.DateTimeField(null=True, blank=True)
    date_fin = models.DateTimeField(null=True, blank=True)

    class Meta:
        verbose_name = "import GLPI"
        verbose_name_plural = "imports GLPI"
        ordering = ["-date_creation"]

    def __str__(self):
        return f"Import GLPI du {timezone.localtime(self.date_creation):%d/%m/%Y %H:%M}"

    @property
    def en_cours(self):
        return self.statut in (self.Statut.EN_ATTENTE, self.Statut.EN_COURS)


class LienGlpi(models.Model):
    """Objet ParcMaster créé à partir d'un objet GLPI : permet de relancer l'import sans doublon."""
    itemtype = models.CharField(max_length=60)
    glpi_id = models.PositiveIntegerField()
    content_type = models.ForeignKey(ContentType, on_delete=models.CASCADE)
    object_id = models.PositiveBigIntegerField()
    objet = GenericForeignKey("content_type", "object_id")
    date = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "correspondance GLPI"
        unique_together = [("itemtype", "glpi_id")]

    def __str__(self):
        return f"{self.itemtype} #{self.glpi_id}"
