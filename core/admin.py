"""Administration Django de tous les modules (configuration et consultation)."""
from django.contrib import admin
from django.contrib.auth.admin import UserAdmin

from comptes.models import GroupeSupport, MappingGroupeAD, Utilisateur, UtilisateurRole
from inventaire.models import (CategorieEquipement, Equipement, Fournisseur, HistoriqueEquipement,
                               InstallationLogiciel, Licence, LicenceAttribution, Logiciel, Marque, Modele)
from kb.models import KbArticle, KbArticleVersion, KbAvis, KbCategorie, KbTag, TicketArticle
from notifications.models import ModeleNotification, NotificationEnvoi, RegleAlerte
from operations.models import (Affectation, AffectationBeneficiaire, AffectationEquipement, Document,
                               ModeleDocument, Mouvement, MouvementLigne, ReceptionAchat, ReceptionLigne, Reforme,
                               ReformeEquipement, RegleValidation, Validation)
from support.models import SLA, CategorieTicket, EmailEntrant, Intervention, Ticket, TicketCommentaire
from .models import Entite, JournalAudit, Localisation, Parametre, PieceJointe

admin.site.site_header = "ParcMaster – Administration"
admin.site.site_title = "ParcMaster"
admin.site.enable_nav_sidebar = False  # la barre latérale ParcMaster la remplace
admin.site.index_title = "Paramètres et données"


def _acces_admin(request):
    """Équipes informatiques (rôles ParcMaster) en plus des comptes « staff »."""
    u = request.user
    return u.is_active and (u.is_staff or getattr(u, "est_gestion", False))


admin.site.has_permission = _acces_admin


class Perimetre:
    """Limite les listes au périmètre (entités) de l'utilisateur, sauf super-administrateur."""
    champ_entite = "entite"

    def get_queryset(self, request):
        from .permissions import filtrer_perimetre
        qs = super().get_queryset(request)
        if request.user.est_super_admin:
            return qs
        return filtrer_perimetre(qs, request.user, self.champ_entite)


def inline(model, extra=0, stacked=False):
    base = admin.StackedInline if stacked else admin.TabularInline
    return type(f"{model.__name__}Inline", (base,), {"model": model, "extra": extra})


class LectureSeule(admin.ModelAdmin):
    """Les opérations passent par les services métier (contrôles, documents, alertes)."""
    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Entite)
class EntiteAdmin(admin.ModelAdmin):
    list_display = ("arborescence", "code", "type", "ref_externe", "responsable", "actif")
    list_filter = ("type", "actif")
    search_fields = ("code", "nom", "ref_externe")
    list_per_page = 200
    inlines = [inline(Localisation)]
    change_list_template = "admin/core/entite/change_list.html"

    @admin.display(description="entité", ordering="chemin")
    def arborescence(self, obj):
        from django.utils.html import format_html
        niveau = max(obj.chemin.count("/") - 2, 0)
        return format_html('<span style="padding-left:{}px;white-space:nowrap">{}{}</span>', niveau * 22,
                           "└ " if niveau else "", obj.nom)

    def get_urls(self):
        from django.urls import path
        return [path("importer/", self.admin_site.admin_view(self.importer_excel), name="core_entite_importer")] \
            + super().get_urls()

    def importer_excel(self, request):
        """Import de l'arborescence depuis un export Excel (aperçu, puis import)."""
        from django.contrib import messages
        from django.core.exceptions import PermissionDenied
        from django.template.response import TemplateResponse
        from .import_entites import ErreurImport, importer
        if not request.user.est_super_admin:
            raise PermissionDenied
        import base64
        import io
        resultat, nom_fichier = None, request.session.get("import_entites_nom", "")
        if request.method == "POST":
            simulation = request.POST.get("action") != "importer"
            fichier = request.FILES.get("fichier")
            if fichier:
                if fichier.size > 5 * 1024 * 1024:
                    messages.error(request, "Fichier trop volumineux (5 Mo au plus).")
                    fichier = None
                else:
                    contenu = fichier.read()
                    request.session["import_entites"] = base64.b64encode(contenu).decode()
                    request.session["import_entites_nom"] = nom_fichier = fichier.name
                    fichier = io.BytesIO(contenu)
            elif request.session.get("import_entites"):
                fichier = io.BytesIO(base64.b64decode(request.session["import_entites"]))
            if fichier is None:
                messages.error(request, "Choisissez un fichier Excel (.xlsx).")
            else:
                try:
                    resultat = importer(fichier, simulation=simulation)
                except ErreurImport as e:
                    messages.error(request, str(e))
                else:
                    if not simulation:
                        request.session.pop("import_entites", None)
                        request.session.pop("import_entites_nom", None)
                        nom_fichier = ""
                        c = resultat["compte"]
                        messages.success(request, f"Import terminé : {c['crees']} entité(s) créée(s), "
                                                  f"{c['maj']} mise(s) à jour, {c['inchangees']} inchangée(s).")
        return TemplateResponse(request, "admin/core/entite/importer.html", {
            **self.admin_site.each_context(request), "title": "Importer l'arborescence des entités",
            "opts": self.model._meta, "resultat": resultat, "nom_fichier": nom_fichier})


@admin.register(Parametre)
class ParametreAdmin(admin.ModelAdmin):
    list_display = ("cle", "description")
    search_fields = ("cle",)


@admin.register(JournalAudit)
class JournalAuditAdmin(LectureSeule):
    list_display = ("date", "utilisateur", "action", "content_type", "objet_repr", "adresse_ip")
    list_filter = ("action", "content_type")
    search_fields = ("objet_repr", "description")

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(Utilisateur)
class UtilisateurAdmin(UserAdmin):
    list_display = ("username", "last_name", "first_name", "email", "entite", "source", "compte_ad", "is_active")
    list_filter = ("groups", "source", "is_active", "entite__type", "entite")
    actions = ["ajouter_au_groupe", "retirer_du_groupe"]

    def _action_groupe(self, request, queryset, ajouter):
        """Ajoute / retire les utilisateurs sélectionnés d'un groupe. Groupe standard : le rôle correspondant
        est attribué (avec le périmètre choisi) ou retiré, et l'appartenance au groupe suit."""
        from django.contrib import messages
        from django.contrib.admin import helpers
        from django.contrib.auth.models import Group
        from django.template.response import TemplateResponse
        from comptes.groupes import GROUPES, synchroniser_groupes
        role_du_groupe = {nom: role for role, nom in GROUPES.items()}
        groupe = Group.objects.filter(pk=request.POST.get("groupe") or 0).first()
        if groupe is not None and request.POST.get("confirmer"):
            entite = Entite.objects.filter(pk=request.POST.get("entite") or 0).first()
            role = role_du_groupe.get(groupe.name)
            n = 0
            for u in queryset:
                if role:
                    if ajouter:
                        UtilisateurRole.objects.get_or_create(utilisateur=u, role=role, entite=entite)
                    else:
                        UtilisateurRole.objects.filter(utilisateur=u, role=role).delete()
                    synchroniser_groupes(u)
                elif ajouter:
                    u.groups.add(groupe)
                else:
                    u.groups.remove(groupe)
                n += 1
            self.message_user(request, f"{n} utilisateur(s) {'ajouté(s) au' if ajouter else 'retiré(s) du'} groupe "
                                       f"« {groupe.name} »" + (f" (rôle {role.label})" if role else "") + ".",
                              messages.SUCCESS)
            return None
        return TemplateResponse(request, "admin/comptes/utilisateur/action_groupe.html", {
            **self.admin_site.each_context(request), "opts": self.model._meta, "objets": queryset,
            "nombre": queryset.count(), "groupes": Group.objects.order_by("name"), "ajouter": ajouter,
            "entites": Entite.objects.filter(actif=True).order_by("chemin"),
            "action": "ajouter_au_groupe" if ajouter else "retirer_du_groupe",
            "selection": request.POST.getlist(helpers.ACTION_CHECKBOX_NAME),
            "tout": request.POST.get("select_across", "0"),
            "title": "Ajouter à un groupe" if ajouter else "Retirer d'un groupe"})

    @admin.action(description="Ajouter à un groupe…")
    def ajouter_au_groupe(self, request, queryset):
        return self._action_groupe(request, queryset, True)

    @admin.action(description="Retirer d'un groupe…")
    def retirer_du_groupe(self, request, queryset):
        return self._action_groupe(request, queryset, False)
    inlines = [inline(UtilisateurRole)]
    search_fields = ("username", "first_name", "last_name", "email", "compte_ad")
    fieldsets = UserAdmin.fieldsets + (
        ("Active Directory", {"fields": ("compte_ad", "source", "ad_guid", "derniere_synchro"),
                              "description": "Renseigner le compte AD (ex. h.badi) pour que cette personne se connecte "
                                             "avec son mot de passe Active Directory. La suppression d'un utilisateur "
                                             "supprime ses affectations ; le matériel est conservé et remis en stock."}),
        ("Organisation", {"fields": ("entite", "fonction", "service", "telephone")}),
    )
    readonly_fields = ("ad_guid", "derniere_synchro")
    delete_confirmation_template = "admin/comptes/utilisateur/delete_confirmation.html"

    def delete_view(self, request, object_id, extra_context=None):
        """Suppression avec option : réaffecter d'abord tout (matériel, licences, tickets) à un autre utilisateur."""
        from django.contrib import messages
        from django.db import transaction
        from comptes.services import resume, transferer
        with transaction.atomic():  # transfert et suppression : tout ou rien
            return self._supprimer(request, object_id, extra_context, messages, resume, transferer)

    def _supprimer(self, request, object_id, extra_context, messages, resume, transferer):
        source = self.get_object(request, object_id)
        if (source is not None and request.method == "POST" and request.POST.get("post")
                and self.has_delete_permission(request, source)):
            cible_id = request.POST.get("reaffecter_a", "")
            if cible_id:
                cible = Utilisateur.objects.filter(pk=cible_id, is_active=True).exclude(pk=source.pk).first()
                if cible is None:
                    from django.http import HttpResponseRedirect
                    messages.error(request, "Utilisateur destinataire introuvable : rien n'a été supprimé.")
                    return HttpResponseRedirect(request.path)
                n = transferer(source, cible, request.user)
                messages.success(request, f"Transféré à {cible} : {n['affectations']} affectation(s), "
                                          f"{n['licences']} licence(s), {n['tickets']} ticket(s) ouvert(s).")
        extra = dict(extra_context or {})
        if source is not None:
            extra["a_transferer"] = resume(source)
            extra["destinataires"] = (Utilisateur.objects.filter(is_active=True).exclude(pk=source.pk)
                                      .order_by("last_name", "first_name", "username"))
        return super().delete_view(request, object_id, extra)


@admin.register(GroupeSupport)
class GroupeSupportAdmin(admin.ModelAdmin):
    filter_horizontal = ("membres",)


@admin.register(Equipement)
class EquipementAdmin(Perimetre, admin.ModelAdmin):
    list_display = ("code_inventaire", "categorie", "modele", "numero_serie", "statut", "entite", "fin_garantie")
    list_filter = ("statut", "categorie__famille", "categorie", "entite")
    search_fields = ("code_inventaire", "numero_serie", "hostname", "nom_netbios", "adresse_ip")

    def get_form(self, request, obj=None, **kwargs):
        from inventaire.formulaires import EquipementForm
        kwargs["form"] = EquipementForm
        return super().get_form(request, obj, **kwargs)

    def get_fieldsets(self, request, obj=None):
        from inventaire.configuration import est_ordinateur
        from inventaire.formulaires import CHAMPS_CONFIG, CHAMPS_CONFIG_PLATS
        champs = [f for f in self.get_fields(request, obj) if f not in CHAMPS_CONFIG_PLATS and f != "caracteristiques"]
        blocs = [(None, {"fields": champs})]
        if obj is None or est_ordinateur(obj):
            blocs.append(("Configuration matérielle", {
                "fields": CHAMPS_CONFIG,
                "description": "Pour les ordinateurs (postes fixes, portables, serveurs). Complétée automatiquement "
                               "par l'import GLPI et par l'agent ParcMaster lorsqu'il est installé sur le poste."}))
        blocs.append(("Autres caractéristiques", {"fields": ["caracteristiques"], "classes": ["collapse"]}))
        return blocs


@admin.register(Licence)
class LicenceAdmin(Perimetre, admin.ModelAdmin):
    list_display = ("__str__", "logiciel", "type", "nb_postes", "date_expiration", "entite")
    list_filter = ("type", "entite")
    inlines = [inline(LicenceAttribution)]


@admin.register(Affectation)
class AffectationAdmin(Perimetre, LectureSeule):
    list_display = ("numero", "type", "entite", "statut", "date_debut", "date_retour_prevue")
    list_filter = ("type", "statut")
    inlines = [inline(AffectationBeneficiaire), inline(AffectationEquipement)]


@admin.register(Mouvement)
class MouvementAdmin(LectureSeule):
    def get_queryset(self, request):
        from django.db.models import Q
        from .permissions import entites_perimetre
        qs = super().get_queryset(request)
        if request.user.est_super_admin:
            return qs
        ent = entites_perimetre(request.user)
        return qs.filter(Q(entite_origine__in=ent) | Q(entite_destination__in=ent))

    list_display = ("numero", "type", "nature", "entite_origine", "entite_destination", "statut")
    list_filter = ("type", "nature", "statut")
    inlines = [inline(MouvementLigne)]


@admin.register(ReceptionAchat)
class ReceptionAdmin(Perimetre, admin.ModelAdmin):
    list_display = ("numero", "fournisseur", "date_reception", "entite", "statut")
    inlines = [inline(ReceptionLigne, 1)]


@admin.register(Reforme)
class ReformeAdmin(Perimetre, admin.ModelAdmin):
    list_display = ("numero", "entite", "date", "sort_final", "statut")
    inlines = [inline(ReformeEquipement, 1)]


@admin.register(Document)
class DocumentAdmin(admin.ModelAdmin):
    list_display = ("numero", "type", "date_generation", "genere_par", "statut_signature")
    list_filter = ("type", "statut_signature")
    search_fields = ("numero",)


@admin.register(Ticket)
class TicketAdmin(Perimetre, admin.ModelAdmin):
    list_display = ("numero", "titre", "priorite", "statut", "canal", "demandeur", "assigne_a", "date_echeance")
    list_filter = ("statut", "priorite", "canal", "categorie")
    search_fields = ("numero", "titre", "description")
    inlines = [inline(TicketCommentaire, stacked=True)]


@admin.register(EmailEntrant)
class EmailEntrantAdmin(admin.ModelAdmin):
    list_display = ("date_reception", "expediteur", "objet", "statut", "ticket")
    list_filter = ("statut",)


@admin.register(KbArticle)
class KbArticleAdmin(admin.ModelAdmin):
    list_display = ("titre", "categorie", "visibilite", "statut", "nb_vues", "date_revision_prevue")
    list_filter = ("statut", "visibilite", "categorie")
    search_fields = ("titre", "contenu")
    filter_horizontal = ("entites", "tags", "modeles", "logiciels", "categories_ticket")


@admin.register(NotificationEnvoi)
class NotificationEnvoiAdmin(LectureSeule):
    list_display = ("date", "code_evenement", "destinataire", "sujet", "statut")
    list_filter = ("statut", "code_evenement")


admin.site.register(Validation, LectureSeule)
admin.site.register(HistoriqueEquipement, LectureSeule)
for _m in (PieceJointe, MappingGroupeAD, CategorieEquipement, Marque, Modele, Fournisseur, Logiciel,
           InstallationLogiciel, RegleValidation, ModeleDocument, SLA, CategorieTicket, Intervention,
           KbCategorie, KbTag, KbArticleVersion, KbAvis, TicketArticle, ModeleNotification, RegleAlerte):
    admin.site.register(_m)


# --- Groupes standard (reflet des rôles) ------------------------------------------------------------
from django.contrib.auth.admin import GroupAdmin as _GroupAdminDjango  # noqa: E402
from django.contrib.auth.models import Group  # noqa: E402

admin.site.unregister(Group)


@admin.register(Group)
class GroupeAdmin(_GroupAdminDjango):
    list_display = ("name", "role_associe", "nb_membres", "nb_droits")
    readonly_fields = ("membres",)
    fields = ("name", "membres", "permissions")

    def get_queryset(self, request):
        from django.db.models import Count
        return super().get_queryset(request).annotate(_membres=Count("user", distinct=True),
                                                      _droits=Count("permissions", distinct=True))

    @admin.display(description="rôle ParcMaster")
    def role_associe(self, obj):
        from comptes.groupes import GROUPES
        from comptes.models import Role
        role = next((r for r, nom in GROUPES.items() if nom == obj.name), None)
        return Role(role).label if role else "— (groupe libre)"

    @admin.display(description="membres", ordering="_membres")
    def nb_membres(self, obj):
        return obj._membres

    @admin.display(description="droits", ordering="_droits")
    def nb_droits(self, obj):
        return obj._droits

    @admin.display(description="membres")
    def membres(self, obj):
        noms = [str(u) for u in obj.user_set.order_by("last_name", "first_name")[:200]]
        return ", ".join(noms) or "Aucun membre. L'appartenance suit les rôles attribués dans la fiche de chaque utilisateur."

    def changelist_view(self, request, extra_context=None):
        extra = {**(extra_context or {}), "aide_page": "Un groupe standard par rôle : ses membres sont mis à jour "
                                                       "automatiquement selon les rôles attribués aux utilisateurs."}
        return super().changelist_view(request, extra)


# « Créé par » est rempli automatiquement (utilisateur connecté) : on ne le propose pas dans les formulaires
for _modele, _ma in admin.site._registry.items():
    if any(f.name == "created_by" for f in _modele._meta.fields) and _ma.fields is None and _ma.fieldsets is None:
        _ma.exclude = tuple(_ma.exclude or ()) + ("created_by",)
