from datetime import timedelta

from django.conf import settings
from django.utils import timezone

# Entrée de la barre latérale active selon l'adresse (espace ParcMaster et administration)
RUBRIQUES = [
    ("/equipements/", "equipements"), ("/tickets/", "tickets"), ("/postes/installer-agent/", "agent"),
    ("/import-glpi/", "glpi"), ("/active-directory/", "ad"),
    ("/admin/inventaire/equipement/", "equipements"), ("/admin/support/ticket/", "tickets"),
    ("/admin/postes/agent/", "agents"), ("/admin/postes/alertesupervision/", "agents"),
    ("/admin/postes/deploiement/", "deploiements"), ("/admin/postes/paquet/", "deploiements"),
    ("/admin/postes/tache/", "deploiements"), ("/admin/postes/reglesupervision/", "agents"),
    ("/admin/inventaire/licence/", "licences"), ("/admin/internet/", "internet"), ("/admin/inventaire/logiciel/", "licences"),
    ("/admin/operations/affectation/", "affectations"), ("/admin/operations/mouvement/", "mouvements"),
    ("/admin/operations/receptionachat/", "mouvements"), ("/admin/operations/reforme/", "mouvements"),
    ("/admin/comptes/utilisateur/", "utilisateurs"), ("/admin/core/entite/", "sites"),
    ("/admin/kb/", "kb"), ("/admin/", "admin"),
]


def rubrique(path):
    if path == "/":
        return "accueil"
    for prefixe, nom in RUBRIQUES:
        if path.startswith(prefixe):
            return nom
    return ""


def global_context(request):
    ctx = {"app_nom": settings.APP_NOM, "static_v": settings.STATIC_VERSION}
    user = getattr(request, "user", None)
    if not (user and user.is_authenticated and getattr(user, "est_gestion", False)):
        return ctx
    # Compteurs de la barre latérale (requêtes légères)
    from support.models import Ticket
    from postes.models import Agent, AlerteSupervision
    from comptes.models import Role
    from core.permissions import filtrer_perimetre
    from internet.models import ConnexionInternet
    tickets = Ticket.objects.filter(statut__in=Ticket.STATUTS_OUVERTS)
    internet = ConnexionInternet.objects.filter(statut=ConnexionInternet.Statut.ACTIVE,
                                                date_expiration__lte=timezone.localdate() + timedelta(days=7))
    agents = Agent.objects.filter(statut=Agent.Statut.ACTIF)
    alertes = AlerteSupervision.objects.filter(date_fin__isnull=True)
    if not user.est_super_admin:
        tickets = filtrer_perimetre(tickets, user)
        agents = filtrer_perimetre(agents, user)
        alertes = filtrer_perimetre(alertes, user, "agent__entite")
        internet = filtrer_perimetre(internet, user)
    limite = timezone.now() - timedelta(minutes=settings.POSTES_INTERVALLE_MINUTES * 3)
    dernier = agents.order_by("-dernier_contact").values_list("dernier_contact", flat=True).first()
    roles = dict(Role.choices)
    codes = user.codes_roles() - {Role.UTILISATEUR}
    ctx.update({
        "pm_page": rubrique(request.path),
        "pm_shell": True,
        "nb_tickets_ouverts": tickets.count(),
        "nb_alertes": alertes.count(),
        "nb_internet_echeance": internet.count(),
        "nb_agents": agents.count(),
        "nb_agents_en_attente": Agent.objects.filter(statut=Agent.Statut.EN_ATTENTE).count() if user.est_super_admin else 0,
        "nb_agents_en_ligne": agents.filter(dernier_contact__gte=limite).count(),
        "dernier_contact_agent": dernier,
        "role_libelle": "Super administrateur" if user.is_superuser else (
            roles.get(sorted(codes)[0]) if codes else (user.fonction or "")),
        "initiales_utilisateur": "".join(p[0] for p in (user.get_full_name() or user.username).split()[:2]).upper(),
    })
    return ctx
