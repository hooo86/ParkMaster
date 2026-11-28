"""Page « Import GLPI » : connexion à l'API, simulation, import en tâche de fond, suivi."""
import subprocess
import sys
from datetime import timedelta

from django.conf import settings
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone

from core.models import Entite, Parametre
from core.permissions import gestion_requise
from .client import ErreurGlpi
from .importeur import MATERIELS, OPTIONS_PAR_DEFAUT, client_configure, executer_import
from .models import ImportGlpi


def _reserve(view):
    @gestion_requise
    def wrapper(request, *args, **kwargs):
        if not request.user.est_super_admin:
            raise PermissionDenied("L'import GLPI est réservé aux super-administrateurs.")
        return view(request, *args, **kwargs)
    return wrapper


def _enregistrer(cle, valeur, description):
    Parametre.objects.update_or_create(cle=cle, defaults={"valeur": valeur, "description": description})


def _config():
    return {"source": Parametre.get("GLPI_SOURCE") or "mysql", "dump_nom": Parametre.get("GLPI_DUMP_NOM") or "",
            "url": Parametre.get("GLPI_URL") or "", "app_token": Parametre.get("GLPI_APP_TOKEN") or "",
            "user_token": Parametre.get("GLPI_USER_TOKEN") or "", "verifier_ssl": Parametre.get("GLPI_VERIFIER_SSL"),
            "db_hote": Parametre.get("GLPI_DB_HOTE") or "", "db_port": Parametre.get("GLPI_DB_PORT") or 3306,
            "db_base": Parametre.get("GLPI_DB_BASE") or "glpi", "db_utilisateur": Parametre.get("GLPI_DB_UTILISATEUR") or "",
            "db_mot_de_passe": Parametre.get("GLPI_DB_MOT_DE_PASSE") or "",
            "db_prefixe": Parametre.get("GLPI_DB_PREFIXE") or "glpi_"}


def _enregistrer_config(request, cfg):
    """Enregistre les paramètres saisis (un jeton ou mot de passe laissé vide conserve l'ancien)."""
    p = request.POST
    source = p.get("source") if p.get("source") in ("api", "mysql", "dump") else "mysql"
    _enregistrer("GLPI_SOURCE", source, "Source de l'import GLPI (dump, mysql ou api)")
    if source == "dump":
        fichier = request.FILES.get("dump")
        if fichier:
            dossier = settings.BASE_DIR / "imports_prives"
            dossier.mkdir(exist_ok=True)
            chemin = dossier / "glpi.sql"
            with open(chemin, "wb") as f:
                for bloc in fichier.chunks():
                    f.write(bloc)
            _enregistrer("GLPI_DUMP_CHEMIN", str(chemin), "Sauvegarde SQL de GLPI déposée")
            _enregistrer("GLPI_DUMP_NOM", f"{fichier.name} ({fichier.size // 1024} Ko, "
                                          f"{timezone.localtime():%d/%m/%Y %H:%M})", "Nom de la sauvegarde GLPI déposée")
    elif source == "api":
        _enregistrer("GLPI_URL", p.get("url", "").strip(), "Adresse du serveur GLPI")
        _enregistrer("GLPI_APP_TOKEN", p.get("app_token", "").strip() or cfg["app_token"], "Jeton d'application de l'API GLPI")
        _enregistrer("GLPI_USER_TOKEN", p.get("user_token", "").strip() or cfg["user_token"], "Jeton d'API de l'utilisateur GLPI")
        _enregistrer("GLPI_VERIFIER_SSL", "1" if p.get("verifier_ssl") == "on" else "0", "Vérifier le certificat GLPI")
    else:
        port = p.get("db_port", "").strip()
        _enregistrer("GLPI_DB_HOTE", p.get("db_hote", "").strip(), "Serveur MySQL de GLPI")
        _enregistrer("GLPI_DB_PORT", port if port.isdigit() else "3306", "Port MySQL de GLPI")
        _enregistrer("GLPI_DB_BASE", p.get("db_base", "").strip() or "glpi", "Base MySQL de GLPI")
        _enregistrer("GLPI_DB_UTILISATEUR", p.get("db_utilisateur", "").strip(), "Compte MySQL (lecture seule) de GLPI")
        _enregistrer("GLPI_DB_MOT_DE_PASSE", p.get("db_mot_de_passe", "") or cfg["db_mot_de_passe"],
                     "Mot de passe du compte MySQL de GLPI")
        _enregistrer("GLPI_DB_PREFIXE", p.get("db_prefixe", "").strip() or "glpi_", "Préfixe des tables GLPI")


def _lancer(job):
    """Exécute l'import dans un processus séparé : la page reste disponible et suit l'avancement."""
    if getattr(settings, "GLPI_IMPORT_SYNCHRONE", False):
        executer_import(job)
        return
    options = {"cwd": str(settings.BASE_DIR), "stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL,
               "stderr": subprocess.DEVNULL, "close_fds": True}
    if sys.platform == "win32":
        options["creationflags"] = subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        options["start_new_session"] = True
    subprocess.Popen([sys.executable, str(settings.BASE_DIR / "manage.py"), "importer_glpi", "--job", str(job.pk)],
                     **options)


@_reserve
def page(request):
    cfg = _config()
    if request.method == "POST":
        action = request.POST.get("action")
        _enregistrer_config(request, cfg)
        if action == "tester":
            try:
                with client_configure() as c:
                    p = c.profil()
                    nb = sum(1 for _ in c.lister("Computer"))
                messages.success(request, f"Connexion réussie à GLPI{' ' + p['version'] if p.get('version') else ''} "
                                          f"(compte {p.get('login') or '?'}) : {nb} ordinateur(s) visible(s).")
            except ErreurGlpi as e:
                messages.error(request, str(e))
            except Exception as e:  # noqa: BLE001 – erreur inattendue du pilote : affichée telle quelle
                messages.error(request, f"Connexion impossible : {e}")
            return redirect("glpi_import")
        if action in ("simulation", "importer"):
            if ImportGlpi.objects.filter(statut__in=[ImportGlpi.Statut.EN_ATTENTE, ImportGlpi.Statut.EN_COURS],
                                         date_creation__gte=timezone.now() - timedelta(hours=3)).exists():
                messages.error(request, "Un import est déjà en cours.")
                return redirect("glpi_import")
            options = {
                "organisation": "organisation" in request.POST, "utilisateurs": "utilisateurs" in request.POST,
                "licences": "licences" in request.POST, "affectations": "affectations" in request.POST,
                "materiels": [m for m in MATERIELS if f"materiel_{m}" in request.POST],
                "entite_racine": request.POST.get("entite_racine", ""),
                "correspondances": {nom.strip(): code.strip() for nom, _, code in
                                    (l.partition("=") for l in request.POST.get("correspondances", "").splitlines())
                                    if nom.strip() and code.strip()},
            }
            job = ImportGlpi.objects.create(simulation=action == "simulation", options=options, lance_par=request.user)
            _lancer(job)
            return redirect("glpi_import_detail", pk=job.pk)
        messages.success(request, "Paramètres GLPI enregistrés.")
        return redirect("glpi_import")

    dernier = ImportGlpi.objects.exclude(simulation=True).filter(statut=ImportGlpi.Statut.TERMINE).first()
    options = dict((dernier.options if dernier else None) or OPTIONS_PAR_DEFAUT)
    options["correspondances_texte"] = chr(10).join(f"{k} = {v}" for k, v in (options.get("correspondances") or {}).items())
    return render(request, "gestion/glpi_import.html", {
        "cfg": cfg, "imports": ImportGlpi.objects.select_related("lance_par")[:10], "materiels": MATERIELS.items(),
        "options": options, "entites": Entite.objects.filter(type=Entite.Type.DG) | Entite.objects.filter(parent__isnull=True),
        "page": "glpi"})


@_reserve
def detail(request, pk):
    job = get_object_or_404(ImportGlpi, pk=pk)
    lignes = [{"nom": nom, "crees": c.get("créés", 0), "maj": c.get("mis à jour", 0), "ignores": c.get("ignorés", 0)}
              for nom, c in (job.compteurs or {}).items()]
    total = {k: sum(l[k] for l in lignes) for k in ("crees", "maj", "ignores")}
    return render(request, "gestion/glpi_import_detail.html", {"job": job, "lignes": lignes, "total": total,
                                                                "page": "glpi"})
