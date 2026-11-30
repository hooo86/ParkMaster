import csv
from datetime import timedelta

from django import forms
from django.contrib import admin, messages
from django.db.models import Count, Sum
from django.http import HttpResponse
from django.utils import timezone
from django.utils.html import format_html

from core.admin import Perimetre
from .models import ConnexionInternet, PaiementAbonnement


def montant(v):
    return "—" if v is None else f"{int(round(v)):,}".replace(",", " ") + " DA"


class EcheanceFilter(admin.SimpleListFilter):
    title = "échéance"
    parameter_name = "echeance"

    def lookups(self, request, model_admin):
        return [("expiree", "Expirées"), ("7", "Dans 7 jours ou moins"), ("30", "Dans 30 jours ou moins"),
                ("sans", "Sans date d'expiration")]

    def queryset(self, request, qs):
        aujourd_hui = timezone.localdate()
        v = self.value()
        if v == "expiree":
            return qs.filter(date_expiration__lt=aujourd_hui)
        if v in ("7", "30"):
            return qs.filter(date_expiration__range=(aujourd_hui, aujourd_hui + timedelta(days=int(v))))
        if v == "sans":
            return qs.filter(date_expiration__isnull=True)
        return qs


class ConnexionForm(forms.ModelForm):
    class Meta:
        model = ConnexionInternet
        fields = "__all__"
        widgets = {"mot_de_passe": forms.PasswordInput(render_value=True, attrs={"autocomplete": "new-password"}),
                   "observations": forms.Textarea(attrs={"rows": 3})}


class PaiementInline(admin.TabularInline):
    model = PaiementAbonnement
    extra = 1
    fields = ("date_paiement", "montant", "periode_debut", "periode_fin", "mode", "reference", "justificatif")
    classes = ["paiements"]


@admin.register(ConnexionInternet)
class ConnexionInternetAdmin(Perimetre, admin.ModelAdmin):
    form = ConnexionForm
    list_display = ("libelle", "echeance", "cout_affiche", "telephone", "adresse_ip", "operateur_court",
                    "entite", "statut_affiche")
    list_filter = (EcheanceFilter, "statut", "type", "operateur", "entite")
    search_fields = ("libelle", "numero_telephone", "numero_contrat", "adresse_ip", "identifiant",
                     "operateur__nom", "entite__nom")
    list_select_related = ("operateur", "entite")
    raw_id_fields = ("equipement",)
    readonly_fields = ("resume_abonnement",)
    inlines = [PaiementInline]
    actions = ["payer_periode_suivante", "exporter_csv"]
    fieldsets = [
        (None, {"fields": ("libelle", ("type", "statut"), "operateur", ("entite", "localisation"))}),
        ("Ligne", {"fields": (("numero_telephone", "numero_contrat"), "contact_support")}),
        ("Réseau", {"fields": (("adresse_ip", "ip_fixe"), ("masque", "passerelle"), "dns", "debit_mbps",
                               ("identifiant", "mot_de_passe"), "equipement")}),
        ("Abonnement", {"fields": (("cout", "periodicite"), ("date_mise_service", "date_expiration"),
                                   "resume_abonnement")}),
        (None, {"fields": ("observations",)}),
    ]

    @admin.display(description="téléphone", ordering="numero_telephone")
    def telephone(self, obj):
        return obj.numero_telephone or "—"

    @admin.display(description="opérateur", ordering="operateur__nom")
    def operateur_court(self, obj):
        return obj.operateur or "—"

    @admin.display(description="coût", ordering="cout")
    def cout_affiche(self, obj):
        if obj.cout is None:
            return "—"
        unite = {1: "mois", 2: "2 mois", 3: "trimestre", 6: "semestre", 12: "an"}.get(obj.periodicite, "période")
        return format_html('<span style="white-space:nowrap">{}</span> / {}', montant(obj.cout), unite)

    @admin.display(description="expiration", ordering="date_expiration")
    def echeance(self, obj):
        j = obj.jours_restants
        if j is None:
            return format_html('<span class="muted">non renseignée</span>')
        date = obj.date_expiration.strftime("%d/%m/%Y")
        if obj.statut != ConnexionInternet.Statut.ACTIVE:
            return date
        if j < 0:
            return format_html('<b style="color:var(--error)">⚠ {} – expirée depuis {} j</b>', date, -j)
        if j <= 7:
            return format_html('<b style="color:var(--error)">{} – dans {} j</b>', date, j)
        if j <= 30:
            return format_html('<b style="color:#d68910">{} – dans {} j</b>', date, j)
        return date

    @admin.display(description="statut", ordering="statut")
    def statut_affiche(self, obj):
        couleur = {"ACTIVE": "var(--success)", "SUSPENDUE": "#d68910"}.get(obj.statut, "#7f8c8d")
        return format_html('<span style="color:{};font-weight:600">{}</span>', couleur, obj.get_statut_display())

    @admin.display(description="résumé")
    def resume_abonnement(self, obj):
        if not obj or not obj.pk:
            return "Enregistrez la connexion, puis saisissez les paiements ci-dessous."
        total = obj.paiements.aggregate(s=Sum("montant"), n=Count("id"))
        dernier = obj.paiements.order_by("-date_paiement").first()
        suivant = obj.periode_suivante()
        return format_html(
            "Coût mensuel : <b>{}</b> · annuel : <b>{}</b><br>{} paiement(s) pour {} au total{}<br>"
            "Prochain paiement : période du {} au {}",
            montant(obj.cout_mensuel), montant(obj.cout_annuel), total["n"], montant(total["s"] or 0),
            f" – dernier le {dernier.date_paiement:%d/%m/%Y}" if dernier else "",
            suivant[0].strftime("%d/%m/%Y"), suivant[1].strftime("%d/%m/%Y"))

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    def save_formset(self, request, form, formset, change):
        for f in formset.forms:
            if f.instance and not f.instance.pk and not f.instance.created_by_id:
                f.instance.created_by = request.user
        super().save_formset(request, form, formset, change)

    @admin.action(description="Enregistrer le paiement de la période suivante (coût de l'abonnement, payé aujourd'hui)")
    def payer_periode_suivante(self, request, queryset):
        faits, ignores = [], []
        for c in queryset:
            if c.cout is None or c.statut == ConnexionInternet.Statut.RESILIEE:
                ignores.append(str(c))
                continue
            p = PaiementAbonnement(connexion=c, created_by=request.user)
            p.save()
            faits.append(f"{c} (jusqu'au {p.periode_fin:%d/%m/%Y})")
        if faits:
            self.message_user(request, "Paiement enregistré : " + " ; ".join(faits), messages.SUCCESS)
        if ignores:
            self.message_user(request, "Ignorées (coût non renseigné ou connexion résiliée) : " + ", ".join(ignores),
                              messages.WARNING)

    @admin.action(description="Exporter en CSV")
    def exporter_csv(self, request, queryset):
        r = HttpResponse(content_type="text/csv; charset=utf-8")
        r["Content-Disposition"] = 'attachment; filename="connexions-internet.csv"'
        r.write("﻿")
        w = csv.writer(r, delimiter=";")
        w.writerow(["Libellé", "Opérateur", "Type", "Statut", "Entité", "Téléphone", "N° contrat", "Adresse IP",
                    "IP fixe", "Débit (Mbit/s)", "Coût (DA)", "Périodicité", "Coût mensuel (DA)", "Expiration",
                    "Jours restants"])
        for c in queryset.select_related("operateur", "entite"):
            w.writerow([c.libelle, c.operateur or "", c.get_type_display(), c.get_statut_display(), c.entite,
                        c.numero_telephone, c.numero_contrat, c.adresse_ip or "", "oui" if c.ip_fixe else "non",
                        c.debit_mbps or "", str(c.cout or "").replace(".", ","), c.get_periodicite_display(),
                        str(c.cout_mensuel or "").replace(".", ","),
                        c.date_expiration.strftime("%d/%m/%Y") if c.date_expiration else "",
                        "" if c.jours_restants is None else c.jours_restants])
        return r

    def changelist_view(self, request, extra_context=None):
        aujourd_hui = timezone.localdate()
        actives = self.get_queryset(request).filter(statut=ConnexionInternet.Statut.ACTIVE)
        mensuel = sum((c.cout_mensuel or 0) for c in actives.only("cout", "periodicite"))
        expirees = actives.filter(date_expiration__lt=aujourd_hui).count()
        proches = actives.filter(date_expiration__range=(aujourd_hui, aujourd_hui + timedelta(days=30))).count()
        aide = (f"{actives.count()} connexion(s) active(s) – coût total {montant(mensuel)} par mois "
                f"({montant(mensuel * 12)} par an). {expirees} expirée(s), {proches} à renouveler sous 30 jours. "
                "Un paiement saisi sur la fiche prolonge automatiquement la date d'expiration.")
        return super().changelist_view(request, {**(extra_context or {}), "aide_page": aide})


@admin.register(PaiementAbonnement)
class PaiementAbonnementAdmin(Perimetre, admin.ModelAdmin):
    champ_entite = "connexion__entite"
    list_display = ("connexion", "date_paiement", "montant_affiche", "periode_debut", "periode_fin", "mode",
                    "reference")
    list_filter = ("mode", "connexion__entite", "connexion__operateur")
    search_fields = ("connexion__libelle", "connexion__numero_telephone", "reference")
    date_hierarchy = "date_paiement"
    list_select_related = ("connexion",)
    raw_id_fields = ("connexion",)
    exclude = ("created_by",)

    @admin.display(description="montant", ordering="montant")
    def montant_affiche(self, obj):
        return montant(obj.montant)

    def save_model(self, request, obj, form, change):
        if not change and not obj.created_by_id:
            obj.created_by = request.user
        super().save_model(request, obj, form, change)

    def changelist_view(self, request, extra_context=None):
        reponse = super().changelist_view(request, extra_context)
        try:
            qs = reponse.context_data["cl"].queryset
            total = qs.aggregate(s=Sum("montant"))["s"] or 0
            reponse.context_data["aide_page"] = f"Total des paiements affichés : {montant(total)}."
        except (AttributeError, KeyError):
            pass
        return reponse
