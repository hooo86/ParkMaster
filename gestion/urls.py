from django.contrib.auth import views as auth_views
from django.urls import path

from comptes import views as ad_views
from glpi import views as glpi_views
from postes import acces, fusion, telechargement

from . import views

urlpatterns = [
    path("", views.tableau_de_bord, name="accueil"),
    path("connexion/", auth_views.LoginView.as_view(redirect_authenticated_user=True), name="login"),
    path("deconnexion/", auth_views.LogoutView.as_view(), name="logout"),
    path("equipements/", views.equipement_liste, name="equipement_liste"),
    path("equipements/colonnes/", views.equipement_colonnes, name="equipement_colonnes"),
    path("equipements/lot/", views.equipement_lot, name="equipement_lot"),
    path("equipements/<int:pk>/", views.equipement_detail, name="equipement_detail"),
    path("equipements/<int:pk>/affecter/", views.equipement_affecter, name="equipement_affecter"),
    path("equipements/<int:pk>/transferer/", views.equipement_transferer, name="equipement_transferer"),
    path("equipements/<int:pk>/restituer/", views.equipement_restituer, name="equipement_restituer"),
    path("equipements/<int:pk>/actualiser/", views.equipement_actualiser, name="equipement_actualiser"),
    path("equipements/<int:pk>/actualisation/", views.equipement_actualisation_etat, name="equipement_actualisation_etat"),
    path("equipements/<int:pk>/changements-vus/", views.equipement_changements_vus, name="equipement_changements_vus"),
    path("tickets/", views.ticket_liste, name="ticket_liste"),
    path("tickets/lot/", views.ticket_lot, name="ticket_lot"),
    path("active-directory/", ad_views.page, name="ad_config"),
    path("import-glpi/", glpi_views.page, name="glpi_import"),
    path("import-glpi/<int:pk>/", glpi_views.detail, name="glpi_import_detail"),
    path("postes/installer-agent/", telechargement.page, name="agent_telechargement"),
    path("postes/<int:pk>/prendre-la-main/", acces.prendre_la_main, name="postes_prendre_la_main"),
    path("postes/<int:pk>/fusionner/", fusion.choisir_equipement, name="postes_fusion_equipement"),
    path("postes/<int:pk>/approuver/", fusion.approuver, name="postes_approuver"),
    path("postes/<int:pk>/fusionner/<int:equipement_pk>/", fusion.fusionner, name="postes_fusionner"),
    path("equipements/<int:pk>/fusionner-poste/", fusion.choisir_poste, name="equipement_fusion_poste"),
    path("postes/<int:pk>/bureau-a-distance/", acces.bureau_a_distance, name="postes_bureau_a_distance"),
    path("postes/Installer-Lanceur-ParcMaster.ps1", acces.lanceur, name="postes_lanceur"),
    path("postes/Installer-Lanceur-ParcMaster.cmd", acces.lanceur_cmd, name="postes_lanceur_cmd"),
    path("postes/installer-agent/cle/", telechargement.generer_cle, name="agent_generer_cle"),
    path("postes/installer-agent/windows.zip", telechargement.windows, name="agent_windows"),
    path("postes/installer-agent/linux.tar.gz", telechargement.linux, name="agent_linux"),
    path("postes/installer-agent/parcmaster-ca.crt", telechargement.certificat, name="agent_certificat"),
    # Écrans pas encore construits (liens des e-mails) : renvoi vers l'administration
    path("tickets/<int:pk>/", views.vers_admin("support_ticket_change"), name="ticket_detail"),
    path("affectations/<int:pk>/", views.vers_admin("operations_affectation_change"), name="affectation_detail"),
    path("mouvements/<int:pk>/", views.vers_admin("operations_mouvement_change"), name="mouvement_detail"),
    path("licences/", views.vers_admin("inventaire_licence_changelist", avec_pk=False), name="licence_liste"),
    path("kb/<int:pk>/modifier/", views.vers_admin("kb_kbarticle_change"), name="kb_modifier"),
]
