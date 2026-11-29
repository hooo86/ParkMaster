"""Console d'administration des postes : parc supervisé, déploiements, tâches, règles et alertes."""
from datetime import timedelta

from django import forms
from django.contrib import admin, messages
from django.db import models
from django.db.models import Count, Q
from django.http import HttpResponseRedirect
from django.urls import reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from core.permissions import filtrer_perimetre
from . import services, supervision
from comptes.models import Role
from core.permissions import entites_perimetre
from .models import (Agent, AlerteSupervision, Deploiement, LogicielDetecte, Paquet, RegleSupervision, Releve,
                     SystemeExploitation, Tache)


def _super_admin(request):
    return request.user.is_authenticated and request.user.est_super_admin


def _peut_deployer(request):
    """Lancer un déploiement d'un paquet existant : super-admin, administrateur d'entité ou technicien."""
    u = request.user
    return u.is_authenticated and (u.est_super_admin or bool(u.codes_roles() & {Role.ADMIN_DR, Role.TECHNICIEN}))


def _jauge(valeur):
    if valeur is None:
        return "—"
    couleur = "#c0392b" if valeur >= 90 else "#d68910" if valeur >= 75 else "#1e8449"
    return format_html('<span style="color:{};font-weight:600">{} %</span>', couleur, f"{valeur:.0f}")


class PerimetreMixin:
    """Un non-super-administrateur ne voit que les postes de son périmètre."""
    champ_entite = "entite"

    def get_queryset(self, request):
        qs = super().get_queryset(request)
        return qs if _super_admin(request) else filtrer_perimetre(qs, request.user, self.champ_entite)


# ---------------------------------------------------------------------------
# Postes supervisés
# ---------------------------------------------------------------------------
class TacheInline(admin.TabularInline):
    model = Tache
    fk_name = "agent"
    extra = 0
    max_num = 0
    can_delete = False
    fields = ("date_creation", "type", "paquet", "statut", "code_retour", "date_fin", "cree_par")
    readonly_fields = fields
    ordering = ["-date_creation"]
    verbose_name_plural = "tâches récentes"

    def get_queryset(self, request):
        depuis = timezone.now() - timedelta(days=30)
        return super().get_queryset(request).filter(date_creation__gte=depuis).select_related("paquet", "cree_par")


class AlerteInline(admin.TabularInline):
    model = AlerteSupervision
    extra = 0
    max_num = 0
    can_delete = False
    fields = ("date_debut", "gravite", "message", "date_fin", "ticket")
    readonly_fields = fields
    verbose_name_plural = "alertes"


class LieFiltre(admin.SimpleListFilter):
    title = "lien avec l'inventaire"
    parameter_name = "lie"

    def lookups(self, request, model_admin):
        return [("non", "Non liés à un équipement"), ("oui", "Liés à un équipement")]

    def queryset(self, request, queryset):
        if self.value() == "non":
            return queryset.filter(equipement__isnull=True)
        if self.value() == "oui":
            return queryset.filter(equipement__isnull=False)
        return queryset


@admin.register(Agent)
class AgentAdmin(PerimetreMixin, admin.ModelAdmin):
    list_display = ("hostname", "etat_connexion", "statut", "os", "entite", "equipement", "utilisateur_connecte",
                    "cpu_", "ram_", "disque_", "nb_alertes", "dernier_contact")
    list_filter = ("statut", LieFiltre, "os", "entite")
    search_fields = ("hostname", "numero_serie", "adresse_ip", "utilisateur_connecte", "equipement__code_inventaire")
    raw_id_fields = ("equipement",)
    readonly_fields = ("identifiant", "hostname", "numero_serie", "os", "os_version", "version_agent", "adresse_ip",
                       "utilisateur_connecte", "dernier_contact", "demarrage", "date_inventaire", "etat_connexion",
                       "mesures", "materiel", "lien_logiciels", "etat_acces")
    change_form_template = "admin/postes/agent/change_form.html"
    fieldsets = (
        (None, {"fields": ("hostname", "statut", "entite", "equipement", "etat_connexion")}),
        ("Accès distant", {"fields": ("etat_acces", "rdp_autorise")}),
        ("Mesures", {"fields": ("mesures",)}),
        ("Système", {"fields": ("os", "os_version", "numero_serie", "adresse_ip", "utilisateur_connecte",
                                "demarrage", "version_agent", "identifiant", "dernier_contact")}),
        ("Inventaire", {"fields": ("date_inventaire", "materiel", "lien_logiciels")}),
    )
    inlines = [AlerteInline, TacheInline]
    actions = ["approuver", "revoquer", "rattacher_auto", "deployer", "demander_inventaire", "redemarrer"]

    def get_queryset(self, request):
        return super().get_queryset(request).select_related("entite", "equipement").annotate(
            _alertes=Count("alertes", filter=Q(alertes__date_fin__isnull=True)))

    def has_add_permission(self, request):
        return False  # les postes s'enregistrent eux-mêmes via l'agent

    def changelist_view(self, request, extra_context=None):
        en_attente = self.get_queryset(request).filter(statut=Agent.Statut.EN_ATTENTE).count()
        if en_attente and request.GET.get("statut__exact") != Agent.Statut.EN_ATTENTE and request.method == "GET":
            url = reverse("admin:postes_agent_changelist") + "?statut__exact=EN_ATTENTE"
            self.message_user(request, format_html(
                '{} poste(s) en attente d\'approbation : <a href="{}">les afficher</a>, puis cochez-les et choisissez '
                '« Approuver les postes sélectionnés » (ou ouvrez un poste et cliquez sur « Approuver le poste »).',
                en_attente, url), messages.WARNING)
        return super().changelist_view(request, extra_context)

    def change_view(self, request, object_id, form_url="", extra_context=None):
        from .acces import peut_acceder
        a = self.get_object(request, object_id)
        extra = dict(extra_context or {})
        extra["acces_possible"] = bool(a and a.os == SystemeExploitation.WINDOWS and a.statut == Agent.Statut.ACTIF
                                       and peut_acceder(request.user))
        extra["fusion_possible"] = bool(a and a.statut != Agent.Statut.REVOQUE and peut_acceder(request.user))
        extra["approbation_possible"] = bool(a and a.statut == Agent.Statut.EN_ATTENTE
                                             and services.peut_approuver(request.user))
        return super().change_view(request, object_id, form_url, extra)

    @admin.display(description="état")
    def etat_acces(self, obj):
        if obj.os != SystemeExploitation.WINDOWS:
            return "Windows uniquement"
        e = obj.acces_distant or {}
        if not e:
            return format_html('<span class="muted">Pas encore rapporté (agent 1.1.0 ou plus requis : mise à jour '
                               'automatique)</span>')
        oui = lambda v: format_html('<b style="color:var(--success)">actif</b>') if v else "inactif"  # noqa: E731
        rdp = oui(e.get("rdp")) if e.get("rdp_disponible", True) else "indisponible (édition Famille)"
        return format_html("Assistance à distance : {} · Bureau à distance : {}{}", oui(e.get("assistance")), rdp,
                           format_html('<div style="color:var(--error)">{}</div>', e["erreur"]) if e.get("erreur") else "")

    @admin.display(description="connexion")
    def etat_connexion(self, obj):
        if obj.en_ligne:
            return format_html('<span style="color:#1e8449">● en ligne</span>')
        return format_html('<span style="color:#7f8c8d">○ hors ligne</span>')

    @admin.display(description="CPU", ordering="cpu")
    def cpu_(self, obj):
        return _jauge(obj.cpu)

    @admin.display(description="RAM", ordering="ram")
    def ram_(self, obj):
        return _jauge(obj.ram)

    @admin.display(description="disque", ordering="disque")
    def disque_(self, obj):
        return _jauge(obj.disque)

    @admin.display(description="alertes", ordering="_alertes")
    def nb_alertes(self, obj):
        if not obj._alertes:
            return "—"
        url = reverse("admin:postes_alertesupervision_changelist") + f"?agent__id__exact={obj.pk}&ouverte=1"
        return format_html('<a href="{}" style="color:#c0392b;font-weight:600">{}</a>', url, obj._alertes)

    @admin.display(description="dernier relevé")
    def mesures(self, obj):
        r = obj.releves.first()
        if r is None:
            return "Aucun relevé reçu."
        lignes = [("CPU", _jauge(r.cpu)), ("RAM", _jauge(r.ram))]
        lignes += [(f"Disque {d.get('volume')}", format_html("{} – {} Go libres sur {} Go", _jauge(d.get("pct")),
                                                           d.get("libre_go"), d.get("total_go"))) for d in r.disques]
        lignes += [(f"Service {k}", v) for k, v in (r.services or {}).items()]
        return format_html('<table>{}</table><p>Relevé du {}</p>',
                           format_html_join("", "<tr><th>{}</th><td>{}</td></tr>", lignes),
                           timezone.localtime(r.date).strftime("%d/%m/%Y %H:%M"))

    @admin.display(description="matériel")
    def materiel(self, obj):
        inv = obj.inventaire or {}
        if not inv:
            return "—"
        lignes = []
        for k, v in inv.items():
            if isinstance(v, list):
                v = " ; ".join(", ".join(f"{a}: {b}" for a, b in x.items()) if isinstance(x, dict) else str(x) for x in v)
            lignes.append((k.replace("_", " "), v))
        return format_html("<table>{}</table>", format_html_join("", "<tr><th>{}</th><td>{}</td></tr>", lignes))

    @admin.display(description="logiciels détectés")
    def lien_logiciels(self, obj):
        n = obj.logiciels_detectes.count()
        url = reverse("admin:postes_logicieldetecte_changelist") + f"?agent__id__exact={obj.pk}"
        return format_html('<a href="{}">{} logiciel(s)</a>', url, n)

    # --- actions ---------------------------------------------------------
    @admin.action(description="Approuver les postes sélectionnés")
    def approuver(self, request, queryset):
        n = 0
        if not services.peut_approuver(request.user):
            self.message_user(request, "Approbation réservée aux administrateurs.", messages.ERROR)
            return
        for a in queryset.exclude(statut=Agent.Statut.ACTIF):
            n += services.approuver(a)
        self.message_user(request, f"{n} poste(s) approuvé(s).")

    @admin.action(description="Révoquer (l'agent ne pourra plus se connecter)")
    def revoquer(self, request, queryset):
        n = 0
        for a in queryset.exclude(statut=Agent.Statut.REVOQUE):
            a.statut = Agent.Statut.REVOQUE
            a.save()
            a.taches.filter(statut__in=Tache.STATUTS_OUVERTS).update(statut=Tache.Statut.ANNULEE)
            n += 1
        self.message_user(request, f"{n} poste(s) révoqué(s).", messages.WARNING)

    @admin.action(description="Installer / désinstaller un logiciel…")
    def deployer(self, request, queryset):
        ids = ",".join(str(pk) for pk in queryset.filter(statut=Agent.Statut.ACTIF).values_list("pk", flat=True))
        if not ids:
            self.message_user(request, "Aucun poste actif sélectionné.", messages.ERROR)
            return None
        return HttpResponseRedirect(reverse("admin:postes_deploiement_add") + f"?agents={ids}")

    def _taches(self, request, queryset, type_, libelle):
        n = sum(1 for a in queryset if services.creer_tache(a, type_, user=request.user))
        self.message_user(request, f"{libelle} demandé sur {n} poste(s) (exécuté au prochain contact).")

    @admin.action(description="Demander un inventaire complet")
    def demander_inventaire(self, request, queryset):
        self._taches(request, queryset, Tache.Type.INVENTAIRE, "Inventaire")

    @admin.action(description="Redémarrer (avec préavis de 5 minutes à l'utilisateur)")
    def redemarrer(self, request, queryset):
        self._taches(request, queryset, Tache.Type.REDEMARRER, "Redémarrage")

    @admin.action(description="Rattacher automatiquement à l'inventaire (n° de série, MAC, nom d'hôte)")
    def rattacher_auto(self, request, queryset):
        lies, restants = 0, []
        for a in queryset.filter(equipement__isnull=True):
            if services.rattacher(a):
                lies += 1
            else:
                restants.append(a.hostname)
        self.message_user(request, f"{lies} poste(s) rattaché(s) à leur équipement.")
        if restants:
            self.message_user(request, f"Sans correspondance unique ({len(restants)}) : {', '.join(restants[:15])}"
                                       f"{'…' if len(restants) > 15 else ''}. Renseignez le champ « Équipement » "
                                       "de ces postes, ou corrigez le n° de série / nom d'hôte dans l'inventaire.",
                              messages.WARNING)


@admin.register(LogicielDetecte)
class LogicielDetecteAdmin(PerimetreMixin, admin.ModelAdmin):
    champ_entite = "agent__entite"
    list_display = ("nom", "version", "editeur", "agent")
    list_filter = ("agent__os",)
    search_fields = ("nom", "editeur", "agent__hostname")
    list_select_related = ("agent",)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Releve)
class ReleveAdmin(PerimetreMixin, admin.ModelAdmin):
    champ_entite = "agent__entite"
    list_display = ("date", "agent", "cpu", "ram", "disques_", "services")
    list_filter = ("agent__os",)
    search_fields = ("agent__hostname",)
    date_hierarchy = "date"
    list_select_related = ("agent",)

    @admin.display(description="disques")
    def disques_(self, obj):
        return ", ".join(f"{d.get('volume')} {d.get('pct')} %" for d in obj.disques)

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


# ---------------------------------------------------------------------------
# Paquets et déploiements (réservés aux super-administrateurs : code exécuté en SYSTEM / root)
# ---------------------------------------------------------------------------
class ReserveSuperAdmin:
    def has_add_permission(self, request, *args):
        return _super_admin(request)

    def has_change_permission(self, request, obj=None):
        return _super_admin(request)

    def has_delete_permission(self, request, obj=None):
        return _super_admin(request)


class FichierRemplacable(forms.ClearableFileInput):
    """Choisir un nouveau fichier remplace l'ancien, même si la case « Effacer » est cochée
    (le comportement standard de Django refuse cette combinaison)."""
    clear_checkbox_label = "Retirer le fichier"
    initial_text = "Fichier actuel"
    input_text = "Remplacer par"

    def value_from_datadict(self, data, files, name):
        envoi = forms.FileInput.value_from_datadict(self, data, files, name)
        if envoi:
            return envoi
        return super().value_from_datadict(data, files, name)


ARCHITECTURES_ETRANGERES = ("arm64", "aarch64", "-arm.", "_arm.", "ia64", "itanium")


@admin.register(Paquet)
class PaquetAdmin(ReserveSuperAdmin, admin.ModelAdmin):
    formfield_overrides = {models.FileField: {"widget": FichierRemplacable}}

    def save_model(self, request, obj, form, change):
        ancien = None
        if change and "fichier" in form.changed_data:
            ancien = Paquet.objects.filter(pk=obj.pk).values_list("fichier", flat=True).first()
        super().save_model(request, obj, form, change)
        if ancien and ancien != obj.fichier.name:
            obj.fichier.storage.delete(ancien)  # l'ancien installateur n'est plus servi à personne
        nom = (obj.fichier.name or "").lower() if obj.fichier else ""
        if any(m in nom for m in ARCHITECTURES_ETRANGERES):
            self.message_user(request, "Attention : le nom du fichier indique un installateur ARM/Itanium. Les PC "
                                       "Intel/AMD exigent la version x64 (sinon échec MSI 1633).", messages.WARNING)

    list_display = ("nom", "version", "methode", "systeme", "logiciel", "actif", "nb_deploiements")
    list_filter = ("methode", "actif")
    search_fields = ("nom", "identifiant")
    readonly_fields = ("sha256",)
    fieldsets = (
        (None, {"fields": ("nom", "version", "methode", "identifiant", "fichier", "sha256", "arguments", "script",
                           "commande_desinstallation", "codes_succes", "delai_minutes", "logiciel", "actif")}),
        ("Raccourci sur le Bureau (Windows)", {"fields": ("raccourci_bureau", "raccourci_nom", "raccourci_cible")}),
    )

    @admin.display(description="système")
    def systeme(self, obj):
        return SystemeExploitation(obj.os).label if obj.os else "—"

    @admin.display(description="déploiements")
    def nb_deploiements(self, obj):
        return obj.deploiements.count()


class TacheDeploiementInline(TacheInline):
    """Avancement par poste : dernière tentative de chaque poste du déploiement."""
    fk_name = "deploiement"
    fields = ("poste", "avancement", "statut_", "code_retour", "date_envoi", "date_fin", "detail", "action_poste")
    readonly_fields = fields
    verbose_name_plural = "avancement par poste"

    ETAPES = ("Créée", "Transmise", "Terminée")

    @admin.display(description="poste")
    def poste(self, obj):
        a = obj.agent
        en_ligne = a.en_ligne
        contact = timezone.localtime(a.dernier_contact).strftime("%d/%m %H:%M") if a.dernier_contact else "jamais"
        return format_html('<a href="{}"><span class="pastille {}" title="{}"></span>{}</a>'
                           '<div class="sous-texte">dernier contact : {}</div>',
                           reverse("admin:postes_agent_change", args=[a.pk]), "ok" if en_ligne else "ko",
                           "En ligne" if en_ligne else "Hors ligne", a.hostname, contact)

    @admin.display(description="avancement")
    def avancement(self, obj):
        S = Tache.Statut
        rang = {S.EN_ATTENTE: 1, S.ENVOYEE: 2}.get(obj.statut, 3)
        classe = {S.REUSSIE: "ok", S.ECHEC: "ko", S.EXPIREE: "ko", S.ANNULEE: "neutre"}.get(obj.statut, "actif")
        etapes = format_html_join("", '<span class="etape {}" title="{}"></span>',
                                  (("faite " + classe if i < rang else "", libelle)
                                   for i, libelle in enumerate(self.ETAPES)))
        if obj.statut == S.EN_ATTENTE:
            texte = "attend le prochain contact du poste"
        elif obj.statut == S.ENVOYEE:
            depuis = int((timezone.now() - obj.date_envoi).total_seconds() // 60) if obj.date_envoi else 0
            texte = f"installation en cours sur le poste ({depuis} min)"
        elif obj.date_fin and obj.date_envoi:
            texte = f"durée : {max(1, int((obj.date_fin - obj.date_envoi).total_seconds() // 60))} min"
        else:
            texte = ""
        return format_html('<div class="etapes">{}</div><div class="sous-texte">{}</div>', etapes, texte)

    @admin.display(description="statut")
    def statut_(self, obj):
        classe = {Tache.Statut.REUSSIE: "ok", Tache.Statut.ECHEC: "ko", Tache.Statut.EXPIREE: "ko",
                  Tache.Statut.ENVOYEE: "actif", Tache.Statut.ANNULEE: "neutre"}.get(obj.statut, "attente")
        n = getattr(obj, "nb_tentatives", 1) or 1
        return format_html('<span class="badge-etat {}">{}</span>{}', classe, obj.get_statut_display(),
                           format_html('<div class="sous-texte">{} tentatives</div>', n) if n > 1 else "")

    @admin.display(description="détail")
    def detail(self, obj):
        sortie = (obj.sortie or "").strip()
        explication = services.expliquer_code(obj)
        if not sortie and not explication:
            return "—"
        court = sortie.splitlines()[-1][:80] if sortie else ""
        return format_html('{}<span title="{}" class="sous-texte">{}</span>',
                           format_html('<div class="explication-code">{}</div>', explication) if explication else "",
                           sortie[-1500:], court)

    @admin.display(description="")
    def action_poste(self, obj):
        """Bouton « Relancer » sur un poste en échec / expiré / annulé (envoie le formulaire vers l'action)."""
        if obj.statut not in (Tache.Statut.ECHEC, Tache.Statut.EXPIREE, Tache.Statut.ANNULEE):
            return ""
        url = reverse("admin:postes_deploiement_action", args=[obj.deploiement_id, "relancer-poste"])
        return format_html('<button type="submit" class="button bouton-ligne" formaction="{}" formmethod="post" '
                           'formnovalidate name="tache" value="{}" title="Relancer sur ce poste">Relancer</button>',
                           url, obj.pk)

    def get_queryset(self, request):
        from django.db.models import OuterRef, Subquery
        tentatives = Tache.objects.filter(services.Q_TACHE_ACTUELLE, deploiement=OuterRef("deploiement"),
                                          agent=OuterRef("agent")).order_by().values("agent").annotate(
            n=Count("pk")).values("n")[:1]
        return (services.filtrer_courantes(admin.TabularInline.get_queryset(self, request))
                .annotate(nb_tentatives=Subquery(tentatives)).select_related("agent", "paquet").order_by("agent__hostname"))


@admin.register(Deploiement)
class DeploiementAdmin(admin.ModelAdmin):
    list_display = ("__str__", "paquet", "action", "statut_global", "avancement_", "date_planifiee", "date_lancement",
                    "created_by")
    list_filter = ("action",)
    filter_horizontal = ("agents", "entites")
    readonly_fields = ("date_lancement",)
    fields = ("nom", "paquet", "action", "agents", "entites", "date_planifiee", "date_lancement")
    inlines = [TacheDeploiementInline]
    actions = ["lancer_maintenant", "relancer_echecs", "annuler_attente"]
    change_form_template = "admin/postes/deploiement/change_form.html"

    # --- actions individuelles depuis la fiche (boutons) ----------------------------------------------
    def get_urls(self):
        from django.urls import path
        return [path("<int:pk>/action/<str:action>/", self.admin_site.admin_view(self.action_fiche),
                     name="postes_deploiement_action")] + super().get_urls()

    def action_fiche(self, request, pk, action):
        from django.core.exceptions import PermissionDenied
        from django.shortcuts import get_object_or_404
        d = get_object_or_404(self.get_queryset(request), pk=pk)
        if request.method != "POST" or not self.has_change_permission(request, d):
            raise PermissionDenied
        if action == "lancer":
            n = services.lancer_maintenant(d, request.user)
            self.message_user(request, f"« {d} » lancé : {n} tâche(s) créée(s)." if n else self._rien_a_lancer(d),
                              messages.SUCCESS if n else messages.WARNING)
        elif action == "relancer":
            self.message_user(request, f"{services.relancer_echecs(d, request.user)} tâche(s) relancée(s).")
        elif action == "relancer-poste":
            t = d.taches.filter(pk=request.POST.get("tache") or 0).first()
            n = services.relancer_echecs(d, request.user, [t], statuts=services.A_RELANCER) if t else 0
            self.message_user(request, f"Tâche relancée sur {t.agent}." if n else "Rien à relancer pour ce poste.",
                              messages.SUCCESS if n else messages.WARNING)
        elif action == "annuler":
            self.message_user(request, f"{services.annuler_en_attente(d)} tâche(s) en attente annulée(s).",
                              messages.WARNING)
        return HttpResponseRedirect(reverse("admin:postes_deploiement_change", args=[d.pk]))

    def change_view(self, request, object_id, form_url="", extra_context=None):
        d = self.get_object(request, object_id)
        extra = dict(extra_context or {})
        if d is not None:
            etat = services.EtatDeploiement(d)
            extra.update({
                "deploiement": d, "peut_agir": self.has_change_permission(request, d), "etat": etat,
                "nb_echecs": etat.echecs, "nb_attente": etat.attente,
                "nb_a_lancer": len(services.postes_a_lancer(d)),
                "nb_cibles": services.postes_cibles(d).count(),
            })
        return super().change_view(request, object_id, form_url, extra)

    # --- actions globales (liste des déploiements) ------------------------------------------------------
    @staticmethod
    def _rien_a_lancer(d):
        cibles = services.postes_cibles(d).count()
        if not cibles:
            return (f"« {d} » : aucun poste ciblé. Vérifiez que les postes choisis (ou ceux des entités) sont "
                    f"approuvés (actifs) et sous {d.paquet.get_methode_display().split(' –')[0]}.")
        return f"« {d} » : rien à lancer, les {cibles} poste(s) ciblé(s) sont déjà réussis ou en cours."

    @admin.action(description="Lancer maintenant (relance sur les postes non réussis)")
    def lancer_maintenant(self, request, queryset):
        n = nb = 0
        for d in queryset:
            if not self.has_change_permission(request, d):
                continue
            k = services.lancer_maintenant(d, request.user)
            n += k
            nb += 1
            if not k:
                self.message_user(request, self._rien_a_lancer(d), messages.WARNING)
        if n:
            self.message_user(request, f"{nb} déploiement(s) lancé(s) : {n} tâche(s) créée(s).")
        elif not nb:
            self.message_user(request, "Vous ne pouvez lancer que vos propres déploiements.", messages.ERROR)

    @admin.action(description="Annuler les tâches pas encore transmises")
    def annuler_attente(self, request, queryset):
        n = sum(services.annuler_en_attente(d) for d in queryset if self.has_change_permission(request, d))
        self.message_user(request, f"{n} tâche(s) en attente annulée(s).", messages.WARNING)

    # La création des paquets est réservée aux super-administrateurs ; leur déploiement est ouvert
    # aux administrateurs d'entité et techniciens, limité aux postes et entités de leur périmètre.
    def has_view_permission(self, request, obj=None):
        return request.user.is_authenticated and request.user.est_gestion

    def has_add_permission(self, request):
        return _peut_deployer(request)

    def has_change_permission(self, request, obj=None):
        return _peut_deployer(request) and (obj is None or _super_admin(request) or obj.created_by_id == request.user.pk)

    def has_delete_permission(self, request, obj=None):
        return _super_admin(request) and (obj is None or not obj.date_lancement)

    def get_queryset(self, request):
        qs = super().get_queryset(request).select_related("paquet", "created_by")
        return qs if _super_admin(request) else qs.filter(created_by=request.user)

    def formfield_for_foreignkey(self, db_field, request, **kwargs):
        if db_field.name == "paquet":
            kwargs["queryset"] = Paquet.objects.filter(actif=True)
        return super().formfield_for_foreignkey(db_field, request, **kwargs)

    def formfield_for_manytomany(self, db_field, request, **kwargs):
        if db_field.name == "agents":
            qs = Agent.objects.filter(statut=Agent.Statut.ACTIF)
            kwargs["queryset"] = qs if _super_admin(request) else filtrer_perimetre(qs, request.user)
        elif db_field.name == "entites" and not _super_admin(request):
            kwargs["queryset"] = entites_perimetre(request.user)
        return super().formfield_for_manytomany(db_field, request, **kwargs)

    @admin.display(description="statut")
    def statut_global(self, obj):
        e = services.EtatDeploiement(obj)
        return format_html('<span class="badge-etat {}">{}</span>', e.code, e.libelle)

    @admin.display(description="avancement")
    def avancement_(self, obj):
        e = services.EtatDeploiement(obj)
        if not e.total:
            return "—"
        return format_html('<div class="barre-avancement" title="{} réussi(s), {} échec(s), {} en cours, {} en attente">'
                           '<span class="ok" style="width:{}%"></span><span class="ko" style="width:{}%"></span>'
                           '<span class="actif" style="width:{}%"></span></div>'
                           '<div class="sous-texte">{} / {} terminé(s) · {} %</div>',
                           e.reussies, e.echecs, e.transmises, e.attente, e.pct_reussies, e.pct_echecs,
                           e.pct_transmises, e.terminees, e.total - e.annulees, e.pourcentage)

    def save_related(self, request, form, formsets, change):
        super().save_related(request, form, formsets, change)
        d = form.instance
        if d.date_lancement:
            # déploiement déjà lancé et modifié : on ajuste les tâches à la nouvelle cible / au nouveau paquet
            if {"paquet", "action", "agents", "entites"} & set(form.changed_data):
                creees, annulees = services.appliquer_modifications(d, request.user)
                self.message_user(request, f"Déploiement modifié : {creees} tâche(s) créée(s), {annulees} tâche(s) en "
                                           f"attente annulée(s). Les postes déjà traités ne sont pas relancés "
                                           f"(bouton « Relancer »).")
            return
        if not d.date_lancement and (d.date_planifiee is None or d.date_planifiee <= timezone.now()):
            n = services.lancer_deploiement(d, request.user)
            cibles = services.postes_cibles(d).count()
            self.message_user(request, f"Déploiement lancé : {n} tâche(s) créée(s) sur {cibles} poste(s) "
                                       f"{d.paquet.get_methode_display().split(' –')[0]} ciblé(s).")

    @admin.action(description="Relancer sur les postes en échec ou expirés")
    def relancer_echecs(self, request, queryset):
        n = sum(services.relancer_echecs(d, request.user) for d in queryset if self.has_change_permission(request, d))
        self.message_user(request, f"{n} tâche(s) relancée(s).")


@admin.register(Tache)
class TacheAdmin(PerimetreMixin, admin.ModelAdmin):
    champ_entite = "agent__entite"
    list_display = ("date_creation", "agent", "type", "paquet", "statut", "code_retour", "date_fin", "cree_par")
    list_filter = ("statut", "type", "agent__os")
    search_fields = ("agent__hostname", "paquet__nom", "sortie")
    list_select_related = ("agent", "paquet", "cree_par")
    readonly_fields = ("agent", "type", "paquet", "deploiement", "message", "statut", "code_retour", "cree_par",
                       "date_creation", "date_envoi", "date_fin", "sortie_")
    exclude = ("sortie",)
    actions = ["annuler"]

    @admin.display(description="sortie")
    def sortie_(self, obj):
        return format_html('<pre style="white-space:pre-wrap;max-height:40em;overflow:auto">{}</pre>', obj.sortie or "—")

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.action(description="Annuler (tâches pas encore transmises)")
    def annuler(self, request, queryset):
        n = queryset.filter(statut=Tache.Statut.EN_ATTENTE).update(statut=Tache.Statut.ANNULEE, date_fin=timezone.now())
        self.message_user(request, f"{n} tâche(s) annulée(s).")


# ---------------------------------------------------------------------------
# Supervision
# ---------------------------------------------------------------------------
@admin.register(RegleSupervision)
class RegleSupervisionAdmin(admin.ModelAdmin):
    list_display = ("nom", "metrique", "seuil", "service", "occurrences", "os", "entite", "gravite", "creer_ticket",
                    "actif")
    list_filter = ("metrique", "gravite", "actif")
    list_editable = ("actif",)

    def has_add_permission(self, request):
        return _super_admin(request)

    def has_change_permission(self, request, obj=None):
        return _super_admin(request)

    def has_delete_permission(self, request, obj=None):
        return _super_admin(request)


class OuverteFiltre(admin.SimpleListFilter):
    title = "état"
    parameter_name = "ouverte"

    def lookups(self, request, model_admin):
        return [("1", "En cours"), ("0", "Terminées")]

    def queryset(self, request, queryset):
        if self.value() == "1":
            return queryset.filter(date_fin__isnull=True)
        if self.value() == "0":
            return queryset.filter(date_fin__isnull=False)
        return queryset


@admin.register(AlerteSupervision)
class AlerteSupervisionAdmin(PerimetreMixin, admin.ModelAdmin):
    champ_entite = "agent__entite"
    list_display = ("date_debut", "gravite_", "agent", "message", "date_fin", "ticket", "acquittee_par")
    list_filter = (OuverteFiltre, "gravite", "regle__metrique", "agent__entite")
    search_fields = ("agent__hostname", "message")
    list_select_related = ("agent", "regle", "ticket", "acquittee_par")
    readonly_fields = ("agent", "regle", "gravite", "message", "valeur", "date_debut", "date_fin", "ticket",
                       "acquittee_par")
    actions = ["acquitter"]

    @admin.display(description="gravité", ordering="gravite")
    def gravite_(self, obj):
        couleur = "#c0392b" if obj.gravite == RegleSupervision.Gravite.CRITIQUE else "#d68910"
        return format_html('<span style="color:{};font-weight:600">{}</span>', couleur, obj.get_gravite_display())

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    @admin.action(description="Acquitter / clôturer")
    def acquitter(self, request, queryset):
        n = 0
        for a in queryset.filter(date_fin__isnull=True).select_related("regle", "agent"):
            supervision.fermer(a, request.user)
            n += 1
        self.message_user(request, f"{n} alerte(s) clôturée(s). Elles se rouvriront si le problème persiste.")
