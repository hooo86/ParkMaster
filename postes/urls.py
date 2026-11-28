from django.urls import path

from . import api

urlpatterns = [
    path("enregistrer/", api.enregistrer, name="api_postes_enregistrer"),
    path("rapport/", api.rapport, name="api_postes_rapport"),
    path("taches/<int:pk>/resultat/", api.resultat, name="api_postes_resultat"),
    path("taches/<int:pk>/fichier/", api.fichier, name="api_postes_fichier"),
    path("agent/script/", api.script_agent, name="api_postes_script_agent"),
]
