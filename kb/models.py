import re
from datetime import timedelta

from django.conf import settings
from django.db import models
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone
from django.utils.text import slugify

from core.models import Horodate


class KbCategorie(models.Model):
    nom = models.CharField("nom", max_length=150)
    parent = models.ForeignKey("self", null=True, blank=True, on_delete=models.CASCADE, related_name="enfants")
    ordre = models.PositiveSmallIntegerField(default=0)
    icone = models.CharField("icône (Bootstrap Icons)", max_length=50, blank=True, default="bi-folder")

    class Meta:
        verbose_name = "catégorie de la base de connaissances"
        verbose_name_plural = "catégories de la base de connaissances"
        ordering = ["ordre", "nom"]

    def __str__(self):
        return f"{self.parent} › {self.nom}" if self.parent else self.nom


class KbTag(models.Model):
    nom = models.CharField(max_length=60, unique=True)

    class Meta:
        verbose_name = "mot-clé"
        ordering = ["nom"]

    def __str__(self):
        return self.nom


class KbArticleQuerySet(models.QuerySet):
    def visibles_pour(self, user):
        qs = self.filter(statut=KbArticle.Statut.PUBLIE)
        if not (user.is_authenticated and user.est_gestion):
            qs = qs.filter(visibilite=KbArticle.Visibilite.PUBLIC)
        if user.is_authenticated and not user.est_super_admin:
            # articles sans restriction OU restreints à une entité ancêtre de celle de l'utilisateur
            if user.entite_id:
                anc = [int(i) for i in user.entite.chemin.strip("/").split("/") if i]
                qs = qs.filter(Q(entites__isnull=True) | Q(entites__in=anc))
            else:
                qs = qs.filter(entites__isnull=True)
        return qs.distinct()

    def recherche(self, texte):
        mots = [m for m in re.findall(r"\w+", (texte or "").lower()) if len(m) > 2]
        if not mots:
            return self.none()
        filtre = Q()
        for m in mots:
            filtre |= (Q(titre__icontains=m) | Q(resume__icontains=m) | Q(contenu__icontains=m)
                       | Q(tags__nom__icontains=m))
        resultats = list(self.filter(filtre).distinct())

        def score(a):
            t = f"{a.titre} {a.resume}".lower()
            c = a.contenu.lower()
            tags = " ".join(a.tags.values_list("nom", flat=True)).lower()
            return sum(5 * (m in t) + 3 * (m in tags) + (m in c) for m in mots)

        resultats.sort(key=lambda a: (-score(a), -a.nb_vues))
        return resultats


class KbArticle(Horodate):
    class Visibilite(models.TextChoices):
        PUBLIC = "PUBLIC", "Public (tous les utilisateurs)"
        INTERNE = "INTERNE", "Interne (techniciens)"

    class Statut(models.TextChoices):
        BROUILLON = "BROUILLON", "Brouillon"
        RELECTURE = "RELECTURE", "En relecture"
        PUBLIE = "PUBLIE", "Publié"
        ARCHIVE = "ARCHIVE", "Archivé"

    titre = models.CharField("titre", max_length=250)
    slug = models.SlugField(max_length=270, unique=True, blank=True)
    resume = models.CharField("résumé", max_length=400, blank=True)
    contenu = models.TextField("contenu", help_text="Texte simple. Lignes commençant par « - » = liste, "
                                                   "« ## » = sous-titre, « ``` » = bloc de code.")
    categorie = models.ForeignKey(KbCategorie, verbose_name="catégorie", null=True, blank=True,
                                  on_delete=models.SET_NULL, related_name="articles")
    visibilite = models.CharField("visibilité", max_length=10, choices=Visibilite.choices, default=Visibilite.PUBLIC)
    statut = models.CharField("statut", max_length=10, choices=Statut.choices, default=Statut.BROUILLON, db_index=True)
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL, related_name="articles_kb")
    relecteur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                                  related_name="+")
    date_publication = models.DateTimeField(null=True, blank=True)
    date_revision_prevue = models.DateField("révision prévue le", null=True, blank=True)
    nb_vues = models.PositiveIntegerField(default=0)
    version = models.PositiveIntegerField(default=1)
    ticket_origine = models.ForeignKey("support.Ticket", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")
    entites = models.ManyToManyField("core.Entite", verbose_name="restreint aux entités", blank=True,
                                     help_text="Vide = visible par toute l'organisation")
    tags = models.ManyToManyField(KbTag, verbose_name="mots-clés", blank=True)
    modeles = models.ManyToManyField("inventaire.Modele", verbose_name="modèles d'équipements liés", blank=True)
    logiciels = models.ManyToManyField("inventaire.Logiciel", verbose_name="logiciels liés", blank=True)
    categories_ticket = models.ManyToManyField("support.CategorieTicket", verbose_name="catégories de tickets liées",
                                               blank=True)

    objects = KbArticleQuerySet.as_manager()

    class Meta:
        verbose_name = "article"
        ordering = ["-date_publication", "titre"]

    def __str__(self):
        return self.titre

    def save(self, *args, **kwargs):
        if not self.slug:
            base = slugify(self.titre)[:250] or "article"
            slug, i = base, 2
            while KbArticle.objects.filter(slug=slug).exclude(pk=self.pk).exists():
                slug, i = f"{base}-{i}", i + 1
            self.slug = slug
        if self.statut == self.Statut.PUBLIE and not self.date_publication:
            self.date_publication = timezone.now()
        if self.statut == self.Statut.PUBLIE and not self.date_revision_prevue:
            self.date_revision_prevue = timezone.localdate() + timedelta(days=365)
        super().save(*args, **kwargs)

    def get_absolute_url(self):
        return reverse("kb_article", args=[self.slug])

    @property
    def taux_utilite(self):
        total = self.avis.count()
        if not total:
            return None
        return round(100 * self.avis.filter(utile=True).count() / total)


class KbArticleVersion(models.Model):
    article = models.ForeignKey(KbArticle, on_delete=models.CASCADE, related_name="versions")
    version = models.PositiveIntegerField()
    titre = models.CharField(max_length=250)
    contenu = models.TextField()
    auteur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, on_delete=models.SET_NULL)
    date = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-version"]
        unique_together = [("article", "version")]


class KbAvis(models.Model):
    article = models.ForeignKey(KbArticle, on_delete=models.CASCADE, related_name="avis")
    utilisateur = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE)
    utile = models.BooleanField()
    commentaire = models.CharField(max_length=500, blank=True)
    date = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "avis"
        verbose_name_plural = "avis"
        unique_together = [("article", "utilisateur")]


class TicketArticle(models.Model):
    class Type(models.TextChoices):
        SUGGERE = "SUGGERE", "Suggéré à la saisie"
        JOINT = "JOINT", "Joint par le technicien"
        A_RESOLU = "A_RESOLU", "A permis la résolution"
        TICKET_EVITE = "TICKET_EVITE", "Ticket évité"

    ticket = models.ForeignKey("support.Ticket", null=True, blank=True, on_delete=models.CASCADE,
                               related_name="articles_lies")
    article = models.ForeignKey(KbArticle, on_delete=models.CASCADE, related_name="liens_tickets")
    type = models.CharField(max_length=15, choices=Type.choices)
    utilisateur = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)
    date = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "lien ticket ↔ article"
        verbose_name_plural = "liens tickets ↔ articles"
