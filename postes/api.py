"""API des agents (JSON, authentification par jeton : « Authorization: Agent <jeton> »).

POST /api/postes/enregistrer/            premier contact (clé d'enrôlement) → jeton
POST /api/postes/rapport/                mesures (+ inventaire) → consignes et tâches
POST /api/postes/taches/<id>/resultat/   résultat d'une tâche
GET  /api/postes/taches/<id>/fichier/    téléchargement de l'installateur d'une tâche
"""
import json
import logging

from urllib.parse import quote

from django.conf import settings
from django.http import FileResponse, Http404, HttpResponse, JsonResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_GET, require_POST

from core.middleware import ip_de_requete
from . import services
from .models import Agent, Tache

log = logging.getLogger("parcinfo")
TAILLE_MAX = 5 * 1024 * 1024


def _json(request):
    if len(request.body) > TAILLE_MAX:
        raise ValueError("requête trop volumineuse")
    donnees = json.loads(request.body or b"{}")
    if not isinstance(donnees, dict):
        raise ValueError("objet JSON attendu")
    return donnees


def _erreur(message, statut):
    return JsonResponse({"erreur": message}, status=statut)


def agent_requis(vue):
    def wrapper(request, *args, **kwargs):
        agent = services.authentifier(request.headers.get("Authorization", ""))
        if agent is None or agent.statut == Agent.Statut.REVOQUE:
            return _erreur("jeton invalide ou révoqué", 401)
        return vue(request, agent, *args, **kwargs)
    wrapper.__name__ = vue.__name__
    return wrapper


@csrf_exempt
@require_POST
def enregistrer(request):
    try:
        agent, jeton = services.enregistrer_agent(_json(request), ip=ip_de_requete(request))
    except (ValueError, UnicodeDecodeError):
        return _erreur("JSON invalide", 400)
    except services.RefusEnregistrement as exc:
        log.warning("Enregistrement d'agent refusé depuis %s : %s", ip_de_requete(request), exc)
        return _erreur(str(exc), 403)
    return JsonResponse({"identifiant": str(agent.identifiant), "jeton": jeton, "statut": agent.statut}, status=201)


@csrf_exempt
@require_POST
@agent_requis
def rapport(request, agent):
    try:
        donnees = _json(request)
    except (ValueError, UnicodeDecodeError):
        return _erreur("JSON invalide", 400)
    try:
        reponse = services.traiter_rapport(agent, donnees, ip=ip_de_requete(request),
                                           base_url=request.build_absolute_uri("/"))
    except Exception:
        log.exception("Rapport du poste %s refusé", agent.hostname)
        return _erreur("erreur interne du serveur (voir le journal du service parcinfo)", 500)
    reponse["statut"] = agent.statut
    return JsonResponse(reponse)


@csrf_exempt
@require_POST
@agent_requis
def resultat(request, agent, pk):
    try:
        donnees = _json(request)
    except (ValueError, UnicodeDecodeError):
        return _erreur("JSON invalide", 400)
    if not services.enregistrer_resultat(agent, pk, donnees):
        return _erreur("tâche inconnue", 404)
    return JsonResponse({"ok": True})


@require_GET
@agent_requis
def script_agent(request, agent):
    """Dernière version du script de l'agent (mise à jour automatique ; l'agent vérifie l'empreinte SHA-256)."""
    s = services.script_agent(agent.os)
    if s is None:
        raise Http404
    return HttpResponse(s["contenu"], content_type="application/octet-stream")


@require_GET
@agent_requis
def fichier(request, agent, pk):
    t = Tache.objects.select_related("paquet").filter(pk=pk, agent=agent, statut=Tache.Statut.ENVOYEE).first()
    if t is None or t.paquet is None or not t.paquet.fichier:
        raise Http404
    f = t.paquet.fichier
    nom = f.name.rsplit("/", 1)[-1]
    if settings.POSTES_X_ACCEL:
        # En production, Nginx sert le fichier (location interne /paquets-internes/) : un gros installateur
        # ne bloque pas un worker Gunicorn pendant tout le téléchargement.
        r = HttpResponse(content_type="application/octet-stream")
        r["X-Accel-Redirect"] = "/paquets-internes/" + quote(f.name)
        r["Content-Disposition"] = f'attachment; filename="{nom}"'
        return r
    return FileResponse(f.open("rb"), as_attachment=True, filename=nom)
