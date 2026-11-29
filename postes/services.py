"""Logique métier des agents : enregistrement, rapports, inventaire, tâches, déploiements."""
import hmac
import logging
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F, OuterRef, Q, Subquery
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from core.models import Entite, Parametre
from inventaire.configuration import (architecture_normalisee, disques_de, ecrire_disques, taille_lisible,
                                      type_disque_normalise)
from .models import Agent, Deploiement, LogicielDetecte, Paquet, Releve, SystemeExploitation, Tache

log = logging.getLogger("parcinfo")

TAILLE_MAX_SORTIE = 20_000
INTERVALLE_INVENTAIRE = timedelta(hours=24)


class RefusEnregistrement(Exception):
    pass


def _texte(v, n):
    # PostgreSQL refuse le caractère nul (fréquent dans les valeurs du registre Windows)
    return str(v or "").replace("\x00", "")[:n]


def _nettoyer(v):
    """Retire récursivement les caractères nuls d'une structure JSON (refusés par PostgreSQL)."""
    if isinstance(v, str):
        return v.replace("\x00", "")
    if isinstance(v, dict):
        return {_nettoyer(k): _nettoyer(x) for k, x in v.items()}
    if isinstance(v, list):
        return [_nettoyer(x) for x in v]
    return v


def _nombre(v):
    try:
        return round(float(v), 1)
    except (TypeError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Enregistrement
# ---------------------------------------------------------------------------
# Numéros de série « bouche-trou » des BIOS : jamais utilisés pour rapprocher un poste
SERIES_BIDON = {"", "0", "00000000", "none", "null", "n/a", "na", "default string", "to be filled by o.e.m.",
                "to be filled by oem", "system serial number", "chassis serial number", "not specified",
                "not applicable", "123456789", "0123456789", "invalid", "serial"}


def serie_exploitable(numero_serie):
    s = (numero_serie or "").strip().lower()
    return len(s) >= 4 and s not in SERIES_BIDON and len(set(s)) > 1


def _equipement_correspondant(numero_serie, hostname, macs=()):
    """Équipement de l'inventaire correspondant au poste : n° de série, puis adresse MAC, puis nom d'hôte.
    Une correspondance n'est retenue que si elle est unique (sinon : rattachement manuel)."""
    from inventaire.models import Equipement, Famille
    qs = (Equipement.objects.filter(categorie__famille__in=[Famille.POSTE, Famille.SERVEUR])
          .exclude(statut=Equipement.Statut.REFORME).filter(agent__isnull=True))
    criteres = []
    if serie_exploitable(numero_serie):
        criteres.append(("n° de série", {"numero_serie__iexact": numero_serie.strip()}))
    for mac in macs or ():
        if mac and len(mac) >= 12:
            criteres.append(("adresse MAC", {"adresse_mac__iexact": mac.strip()}))
    if hostname and hostname.strip():
        criteres.append(("nom NetBIOS", {"nom_netbios__iexact": hostname.strip()}))
        criteres.append(("nom d'hôte", {"hostname__iexact": hostname.strip()}))
    for _, filtre in criteres:
        trouves = list(qs.filter(**filtre)[:2])
        if len(trouves) == 1:
            return trouves[0]
    return None


def rattacher(agent, macs=()):
    """Lie le poste supervisé à son équipement d'inventaire s'il n'est pas déjà lié. Renvoie l'équipement ou None."""
    from inventaire.models import HistoriqueEquipement
    if agent.equipement_id:
        return agent.equipement
    if not macs:
        macs = [c.get("mac") for c in (agent.inventaire or {}).get("reseau") or [] if isinstance(c, dict)]
    serie = agent.numero_serie or (agent.inventaire or {}).get("numero_serie") or ""
    e = _equipement_correspondant(serie, agent.hostname, macs)
    if e is None:
        return None
    agent.equipement, agent.entite = e, e.entite
    agent.save(update_fields=["equipement", "entite", "updated_at"])
    HistoriqueEquipement.objects.create(equipement=e, type_evenement=HistoriqueEquipement.Type.MODIFICATION,
                                        description=f"Lié au poste supervisé {agent.hostname} (agent ParcMaster)")
    return e


@transaction.atomic
def enregistrer_agent(donnees, ip=None):
    """Premier contact d'un agent. Renvoie (agent, jeton en clair) ; le jeton n'est jamais stocké en clair."""
    cle_attendue = str(Parametre.get("POSTES_CLE_ENROLEMENT") or "")
    cle = str(donnees.get("cle_enrolement") or "")
    if not cle_attendue or not hmac.compare_digest(cle.encode(), cle_attendue.encode()):
        raise RefusEnregistrement("Clé d'enregistrement invalide ou enregistrement fermé.")
    hostname = _texte(donnees.get("hostname"), 100).strip()
    if not hostname:
        raise RefusEnregistrement("Nom d'hôte manquant.")
    os_ = str(donnees.get("os") or "").upper()
    if os_ not in SystemeExploitation.values:
        raise RefusEnregistrement("Système non pris en charge.")
    numero_serie = _texte(donnees.get("numero_serie"), 100).strip()

    # Réinstallation d'un poste déjà connu : on remplace l'ancien enregistrement
    agent = None
    if numero_serie:
        agent = Agent.objects.filter(numero_serie__iexact=numero_serie, hostname__iexact=hostname).first()
    if agent is None:
        agent = Agent(hostname=hostname, numero_serie=numero_serie, os=os_)
    jeton = agent.nouveau_jeton()
    # Un enregistrement (ou ré-enregistrement) repasse par l'approbation, sauf approbation automatique :
    # quiconque connaît la clé d'enrôlement ne doit pas pouvoir prendre la place d'un poste existant.
    agent.statut = Agent.Statut.ACTIF if Parametre.get("POSTES_APPROBATION_AUTO") else Agent.Statut.EN_ATTENTE
    agent.os = os_
    agent.os_version = _texte(donnees.get("os_version"), 200)
    agent.version_agent = _texte(donnees.get("version_agent"), 20)
    agent.adresse_ip = ip
    if agent.equipement_id is None:
        agent.equipement = _equipement_correspondant(numero_serie, hostname)
    if agent.equipement_id:
        agent.entite = agent.equipement.entite
    elif donnees.get("entite"):
        agent.entite = Entite.objects.filter(code__iexact=str(donnees["entite"])).first() or agent.entite
    agent.inventaire_demande = True
    agent.save()
    return agent, jeton


def authentifier(entete):
    """Retrouve l'agent à partir de l'en-tête « Authorization: Agent <jeton> »."""
    if not entete or not entete.startswith("Agent "):
        return None
    jeton = entete[6:].strip()
    if not jeton:
        return None
    return Agent.objects.select_related("entite", "equipement").filter(jeton_hash=Agent.empreinte(jeton)).first()


# ---------------------------------------------------------------------------
# Rapport périodique
# ---------------------------------------------------------------------------
def traiter_rapport(agent, donnees, ip=None, base_url=None):
    """Enregistre mesures et inventaire, évalue la supervision et renvoie les consignes pour l'agent.

    Un problème sur l'inventaire ou la supervision est journalisé mais ne bloque pas le rapport : le poste
    reçoit quand même ses tâches (sinon un seul logiciel au nom invalide empêcherait tout déploiement)."""
    from .supervision import evaluer_releve
    donnees = _nettoyer(donnees)
    maintenant = timezone.now()
    mesures = donnees.get("mesures") or {}
    disques = []
    for d in (mesures.get("disques") or [])[:30]:
        if isinstance(d, dict):
            disques.append({"volume": _texte(d.get("volume"), 50), "total_go": _nombre(d.get("total_go")),
                            "libre_go": _nombre(d.get("libre_go")), "pct": _nombre(d.get("pct"))})
    services = {_texte(k, 150): _texte(v, 30) for k, v in list((mesures.get("services") or {}).items())[:100]}
    releve = Releve.objects.create(agent=agent, date=maintenant, cpu=_nombre(mesures.get("cpu")),
                                   ram=_nombre(mesures.get("ram")), disques=disques, services=services)

    if isinstance(donnees.get("acces_distant"), dict):
        a = donnees["acces_distant"]
        Agent.objects.filter(pk=agent.pk).update(acces_distant={
            "assistance": bool(a.get("assistance")), "rdp": bool(a.get("rdp")),
            "rdp_disponible": a.get("rdp_disponible", True) is not False,
            "erreur": _texte(a.get("erreur"), 500), "date": maintenant.isoformat()})
    champs = {"dernier_contact": maintenant, "cpu": releve.cpu, "ram": releve.ram, "disque": releve.disque_max,
              "adresse_ip": ip or agent.adresse_ip,
              "utilisateur_connecte": _texte(donnees.get("utilisateur_connecte"), 150),
              "version_agent": _texte(donnees.get("version_agent"), 20) or agent.version_agent,
              "os_version": _texte(donnees.get("os_version"), 200) or agent.os_version}
    demarrage = parse_datetime(str(donnees.get("demarrage") or ""))
    if demarrage:
        champs["demarrage"] = demarrage
    # update() plutôt que save() : pas d'entrée de journal d'audit à chaque contact
    Agent.objects.filter(pk=agent.pk).update(**champs)
    for k, v in champs.items():
        setattr(agent, k, v)

    inv = donnees.get("inventaire") if isinstance(donnees.get("inventaire"), dict) else None
    try:
        with transaction.atomic():
            if not agent.equipement_id:
                # Poste pas encore lié : nouvel essai à chaque contact (l'équipement a pu être créé ou renommé depuis)
                if inv and inv.get("numero_serie") and not agent.numero_serie:
                    agent.numero_serie = _texte(inv["numero_serie"], 100).strip()
                    Agent.objects.filter(pk=agent.pk).update(numero_serie=agent.numero_serie)
                macs = [c.get("mac") for c in (inv or {}).get("reseau") or [] if isinstance(c, dict)]
                rattacher(agent, macs)
            if inv:
                enregistrer_inventaire(agent, inv)
    except Exception:
        log.exception("Inventaire du poste %s non enregistré", agent.hostname)
        agent.refresh_from_db()
    try:
        with transaction.atomic():
            evaluer_releve(agent, releve)
    except Exception:
        log.exception("Supervision du poste %s non évaluée", agent.hostname)
    try:
        planifier_mise_a_jour_agent(agent)
    except Exception:
        log.exception("Mise à jour de l'agent %s non planifiée", agent.hostname)
    return consignes(agent, base_url)


def consignes(agent, base_url=None):
    from django.urls import reverse
    from .models import RegleSupervision
    services = sorted({r.service for r in RegleSupervision.objects.filter(
        actif=True, metrique=RegleSupervision.Metrique.SERVICE).exclude(service="") if r.s_applique_a(agent)})
    inventaire_du = (agent.inventaire_demande or not agent.date_inventaire
                     or timezone.now() - agent.date_inventaire > INTERVALLE_INVENTAIRE)
    reponse = {"intervalle_minutes": settings.POSTES_INTERVALLE_MINUTES, "services_surveilles": services,
               "inventaire_requis": bool(inventaire_du), "taches": taches_a_transmettre(agent, base_url)}
    if agent.os == SystemeExploitation.WINDOWS and agent.statut == Agent.Statut.ACTIF:
        reponse["acces_distant"] = acces_distant_souhaite(agent)
        script = script_agent(agent.os)
        if script and _version(agent.version_agent) >= VERSION_AUTO_MAJ:
            # l'agent se met à jour lui-même (vérification SHA-256)
            reponse["agent"] = {"version": script["version"], "sha256": script["sha256"],
                                "url": (base_url or settings.APP_URL).rstrip("/") + reverse("api_postes_script_agent")}
    return reponse


VERSION_AUTO_MAJ = (1, 1, 0)   # première version de l'agent Windows capable de se mettre à jour seule


def _version(v):
    try:
        return tuple(int(x) for x in str(v or "0").strip().split(".")[:3])
    except ValueError:
        return (0,)


def paquet_mise_a_jour_agent(os_=SystemeExploitation.WINDOWS):
    """Paquet interne (non proposé aux déploiements) qui remplace le script d'un agent trop ancien pour se mettre
    à jour seul. Le script embarque l'agent en base64 : aucun téléchargement supplémentaire."""
    import base64
    script = script_agent(os_)
    if script is None:
        return None
    nom = "Agent ParcInfo (mise à jour)"
    p = Paquet.objects.filter(nom=nom, version=script["version"], methode=Paquet.Methode.POWERSHELL).first()
    if p is None:
        contenu = base64.b64encode(script["contenu"]).decode()
        p = Paquet.objects.create(
            nom=nom, version=script["version"], methode=Paquet.Methode.POWERSHELL, actif=False, delai_minutes=5,
            script="\n".join([
                r"$dest = Join-Path $env:ProgramFiles 'ParcInfo\ParcInfoAgent.ps1'",
                f"$b64 = '{contenu}'",
                "[IO.File]::WriteAllBytes($dest, [Convert]::FromBase64String($b64))",
                f"'Agent ParcInfo mis a jour en {script['version']} (pris en compte au prochain passage).'",
            ]))
    return p


def planifier_mise_a_jour_agent(agent):
    """Agent Windows plus ancien que le serveur et incapable de se mettre à jour seul : tâche de mise à jour
    (une seule à la fois ; pas de nouvel essai pendant 24 h après un échec)."""
    script = script_agent(agent.os) if agent.os == SystemeExploitation.WINDOWS else None
    if (script is None or agent.statut != Agent.Statut.ACTIF or not agent.version_agent
            or _version(agent.version_agent) >= VERSION_AUTO_MAJ
            or _version(agent.version_agent) >= _version(script["version"])):
        return None
    p = paquet_mise_a_jour_agent(agent.os)
    if p is None or Tache.objects.filter(agent=agent, paquet=p, statut__in=[Tache.Statut.ECHEC, Tache.Statut.EXPIREE],
                                         date_fin__gte=timezone.now() - timedelta(hours=24)).exists():
        return None
    return creer_tache(agent, Tache.Type.SCRIPT, p)


def acces_distant_souhaite(agent):
    """Configuration d'accès distant que l'agent doit appliquer (idempotent, vérifiée à chaque contact)."""
    groupes = [g.strip() for g in str(Parametre.get("POSTES_ASSISTANCE_GROUPES") or "").replace(";", ",").split(",")
               if g.strip()]
    return {"assistance": bool(Parametre.get("POSTES_ASSISTANCE")), "groupes": groupes[:20],
            "rdp": bool(agent.rdp_autorise)}


_CACHE_SCRIPTS = {}


def script_agent(os_):
    """Script de l'agent livré avec le serveur (pour la mise à jour automatique) : contenu, version, SHA-256."""
    import hashlib
    import re
    fichiers = {SystemeExploitation.WINDOWS: ("windows/ParcInfoAgent.ps1", r"\$VERSION\s*=\s*'([^']+)'")}
    if os_ not in fichiers:
        return None
    chemin = settings.BASE_DIR / "agent" / fichiers[os_][0]
    try:
        mtime = chemin.stat().st_mtime
    except OSError:
        return None
    cache = _CACHE_SCRIPTS.get(os_)
    if cache and cache["mtime"] == mtime:
        return cache
    contenu = chemin.read_bytes()
    m = re.search(fichiers[os_][1], contenu.decode("utf-8-sig", "replace"))
    if not m:
        return None
    cache = {"mtime": mtime, "contenu": contenu, "version": m.group(1),
             "sha256": hashlib.sha256(contenu).hexdigest()}
    _CACHE_SCRIPTS[os_] = cache
    return cache


# ---------------------------------------------------------------------------
# Inventaire
# ---------------------------------------------------------------------------
def enregistrer_inventaire(agent, inv):
    materiel = {k: inv.get(k) for k in ("fabricant", "modele", "numero_serie", "processeur", "ram_go",
                                         "disques", "reseau", "bios", "os", "architecture", "domaine") if k in inv}
    logiciels = [l for l in (inv.get("logiciels") or [])[:3000] if isinstance(l, dict) and l.get("nom")]
    maintenant = timezone.now()
    with transaction.atomic():
        if agent.date_inventaire:  # pas au tout premier inventaire : rien à comparer
            detecter_changements(agent, agent.inventaire or {}, materiel, logiciels, maintenant)
        Agent.objects.filter(pk=agent.pk).update(inventaire=materiel, date_inventaire=maintenant,
                                                 inventaire_demande=False)
        agent.inventaire, agent.date_inventaire, agent.inventaire_demande = materiel, maintenant, False
        LogicielDetecte.objects.filter(agent=agent).delete()
        LogicielDetecte.objects.bulk_create([
            LogicielDetecte(agent=agent, nom=_texte(l["nom"], 255), editeur=_texte(l.get("editeur"), 255),
                            version=_texte(l.get("version"), 100)) for l in logiciels])
        if agent.equipement_id:
            _maj_equipement(agent, materiel)
            _rapprocher_logiciels(agent)


# Caractéristiques matérielles surveillées : (clé de l'inventaire, libellé, mise en forme)
def _go(v):
    return f"{v} Go" if v not in (None, "") else ""


def _disques(v):
    return " + ".join(sorted(f"{d.get('modele') or 'disque'} {d.get('taille_go')} Go".strip()
                             for d in v or [] if isinstance(d, dict) and d.get("taille_go")))


def _cartes(v):
    # cartes réseau par adresse MAC (les IP changent trop souvent pour être un « changement de configuration »)
    return ", ".join(sorted({str(c.get("mac")).upper() for c in v or [] if isinstance(c, dict) and c.get("mac")}))


MATERIEL_SURVEILLE = [
    ("processeur", "Processeur", str), ("ram_go", "Mémoire", _go), ("disques", "Stockage", _disques),
    ("os", "Système", str), ("bios", "BIOS", str), ("numero_serie", "N° de série", str),
    ("fabricant", "Fabricant", str), ("modele", "Modèle", str), ("architecture", "Architecture", str),
    ("reseau", "Cartes réseau", _cartes),
]


def detecter_changements(agent, ancien, nouveau, logiciels, date=None):
    """Compare deux inventaires et enregistre un ChangementConfiguration s'il y a une différence."""
    from .models import ChangementConfiguration
    materiel = []
    for cle, libelle, forme in MATERIEL_SURVEILLE:
        if cle not in nouveau or cle not in ancien:
            continue  # information non remontée par l'un des deux inventaires : pas un changement
        avant, apres = (forme(ancien.get(cle)) or "").strip(), (forme(nouveau.get(cle)) or "").strip()
        if avant != apres:
            materiel.append({"champ": libelle, "avant": avant or "—", "apres": apres or "—"})
    avant_log = {n.lower(): (n, v) for n, v in agent.logiciels_detectes.values_list("nom", "version")}
    apres_log = {}
    for l in logiciels:
        nom = _texte(l["nom"], 255)
        apres_log[nom.lower()] = (nom, _texte(l.get("version"), 100))
    ajoutes = sorted(f"{n} {v}".strip() for k, (n, v) in apres_log.items() if k not in avant_log)
    retires = sorted(f"{n} {v}".strip() for k, (n, v) in avant_log.items() if k not in apres_log)
    maj = sorted(({"nom": n, "avant": avant_log[k][1], "apres": v} for k, (n, v) in apres_log.items()
                  if k in avant_log and avant_log[k][1] != v), key=lambda x: x["nom"].lower())
    if not (materiel or ajoutes or retires or maj):
        return None
    date = date or timezone.now()
    # De simples mises à jour de version (navigateurs, antivirus…) arrivent presque chaque jour : elles sont
    # gardées dans l'historique mais ne déclenchent pas d'alerte (déjà « vues »).
    alerte = bool(materiel or ajoutes or retires)
    return ChangementConfiguration.objects.create(
        agent=agent, equipement_id=agent.equipement_id, date=date, materiel=materiel,
        logiciels_ajoutes=ajoutes[:500], logiciels_retires=retires[:500], logiciels_maj=maj[:500],
        vu_le=None if alerte else date)


def approuver(agent):
    """Active un poste en attente : il recevra ses tâches et sa configuration au prochain contact."""
    if agent.statut == Agent.Statut.ACTIF:
        return False
    agent.statut = Agent.Statut.ACTIF
    if agent.equipement_id and not agent.entite_id:
        agent.entite = agent.equipement.entite
    agent.save()
    return True


def peut_approuver(user):
    """Approuver un poste lui ouvre l'administration à distance : super-administrateur ou administrateur d'entité."""
    from comptes.models import Role
    return user.is_authenticated and (user.est_super_admin or Role.ADMIN_DR in user.codes_roles())


def demander_actualisation(agent, user=None):
    """Inventaire complet immédiat (au prochain contact du poste, ≤ intervalle de l'agent)."""
    Agent.objects.filter(pk=agent.pk).update(inventaire_demande=True)
    return creer_tache(agent, Tache.Type.INVENTAIRE, user=user)


# Fabricants tels que Windows / le BIOS les déclarent → nom de marque usuel
MARQUES_CONNUES = [("hewlett", "HP"), ("hp ", "HP"), ("hp", "HP"), ("dell", "Dell"), ("lenovo", "Lenovo"),
                   ("asus", "ASUS"), ("acer", "Acer"), ("microsoft", "Microsoft"), ("fujitsu", "Fujitsu"),
                   ("toshiba", "Toshiba"), ("samsung", "Samsung"), ("msi", "MSI"), ("micro-star", "MSI"),
                   ("gigabyte", "Gigabyte"), ("apple", "Apple"), ("vmware", "VMware"), ("intel", "Intel")]
FABRICANTS_BIDON = {"", "to be filled by o.e.m.", "system manufacturer", "default string", "o.e.m.", "oem",
                    "not applicable", "none"}
MODELES_BIDON = {"", "to be filled by o.e.m.", "system product name", "default string", "not applicable", "none"}


def marque_usuelle(fabricant):
    f = (fabricant or "").strip()
    if f.lower() in FABRICANTS_BIDON:
        return ""
    bas = f.lower()
    for prefixe, nom in MARQUES_CONNUES:
        if bas == prefixe.strip() or bas.startswith(prefixe):
            return nom
    # « Société XYZ Inc. » → « Société XYZ »
    import re
    return re.sub(r"[\s,]+(inc\.?|corp\.?|corporation|co\.,? ?ltd\.?|ltd\.?|gmbh|s\.?a\.?s?)$", "", f, flags=re.I).strip()[:100]


def modele_depuis_inventaire(materiel, categorie):
    """(marque, modèle) de l'inventaire de l'agent → objet Modele de l'inventaire (créé au besoin), ou None."""
    from inventaire.models import Marque, Modele
    marque_nom = marque_usuelle(materiel.get("fabricant"))
    reference = _texte(materiel.get("modele"), 150).strip()
    if not marque_nom or reference.lower() in MODELES_BIDON:
        return None
    marque = Marque.objects.filter(nom__iexact=marque_nom).first() or Marque.objects.create(nom=marque_nom)
    # « HP ProDesk 600 G4 » : la marque est souvent répétée en tête de la référence
    if reference.lower().startswith(marque.nom.lower() + " "):
        reference = reference[len(marque.nom) + 1:].strip()
    return (Modele.objects.filter(marque=marque, reference__iexact=reference).first()
            or Modele.objects.create(marque=marque, reference=reference, categorie=categorie))


def stockage_depuis_inventaire(materiel):
    """Disques internes remontés par l'agent → [{"taille": "256 Go", "type": "SSD"}, …] (type : agent 1.2.0+)."""
    liste = []
    for d in materiel.get("disques") or []:
        if not isinstance(d, dict) or not d.get("taille_go"):
            continue
        try:
            taille = taille_lisible(float(d["taille_go"]) * 1024)
        except (TypeError, ValueError):
            continue
        type_ = type_disque_normalise(d.get("type") or "") or type_disque_normalise(d.get("modele") or "")
        liste.append({"taille": taille, "type": "" if type_ == "Autre" else type_})
    return liste


def _maj_equipement(agent, materiel):
    """Reporte sur la fiche d'inventaire ce que l'agent a découvert : nom NetBIOS, IP, MAC, marque et modèle (s'ils
    manquent), configuration (processeur, mémoire, stockage, système et architecture). Le nom d'hôte saisi
    (ex. nom GLPI) est conservé : le nom réseau du poste va dans « nom NetBIOS »."""
    e = agent.equipement
    modifie = False
    if agent.hostname and e.nom_netbios != agent.hostname:
        e.nom_netbios, modifie = agent.hostname, True
    if agent.hostname and not e.hostname:
        e.hostname, modifie = agent.hostname, True
    if not e.modele_id:
        m = modele_depuis_inventaire(materiel, e.categorie)
        if m:
            e.modele, modifie = m, True
    if agent.adresse_ip and str(e.adresse_ip or "") != str(agent.adresse_ip):
        e.adresse_ip, modifie = agent.adresse_ip, True
    cartes = [c for c in materiel.get("reseau") or [] if isinstance(c, dict) and c.get("mac")]
    if cartes and not e.adresse_mac:
        e.adresse_mac, modifie = _texte(cartes[0]["mac"], 17), True
    if materiel.get("numero_serie") and not e.numero_serie:
        e.numero_serie, modifie = _texte(materiel["numero_serie"], 100), True
    carac = dict(e.caracteristiques or {})
    disques = materiel.get("disques") or []
    nouvelles = {
        "CPU": materiel.get("processeur"),
        "RAM": f"{materiel['ram_go']} Go" if materiel.get("ram_go") else None,
        "OS": materiel.get("os") or agent.os_version,
        "Architecture": architecture_normalisee(materiel.get("architecture")),
    }
    for k, v in nouvelles.items():
        if v and carac.get(k) != v:
            carac[k], modifie = v, True
    liste = stockage_depuis_inventaire(materiel)
    if liste and disques_de(carac) != liste:
        ecrire_disques(carac, liste)
        modifie = True
    if modifie:
        e.caracteristiques = carac
        e.save()


def _rapprocher_logiciels(agent):
    """Met à jour les installations de l'inventaire pour les logiciels déclarés au catalogue.

    Seuls les logiciels du catalogue (Inventaire › Logiciels) sont suivis : un logiciel détecté
    correspond si son nom commence par le nom du catalogue (« Mozilla Firefox (x64 fr) » → « Mozilla Firefox »).
    """
    from inventaire.models import InstallationLogiciel, Logiciel
    detectes = list(agent.logiciels_detectes.values_list("nom", "version"))
    trouves = {}
    for logiciel in Logiciel.objects.all():
        ref = logiciel.nom.lower()
        for nom, version in detectes:
            if nom.lower().startswith(ref):
                trouves[logiciel.pk] = version[:50]
                break
    existants = {i.logiciel_id: i for i in InstallationLogiciel.objects.filter(equipement=agent.equipement)}
    for logiciel_id, version in trouves.items():
        inst = existants.get(logiciel_id)
        if inst is None:
            InstallationLogiciel.objects.create(equipement=agent.equipement, logiciel_id=logiciel_id, version=version,
                                                date_installation=timezone.localdate())
        elif inst.version != version:
            InstallationLogiciel.objects.filter(pk=inst.pk).update(version=version)
    for logiciel_id, inst in existants.items():
        if logiciel_id not in trouves:
            inst.delete()


# ---------------------------------------------------------------------------
# Tâches
# ---------------------------------------------------------------------------
def creer_tache(agent, type_, paquet=None, message="", user=None, deploiement=None):
    if agent.statut != Agent.Statut.ACTIF:
        return None
    if paquet is not None and paquet.os != agent.os:
        return None
    if type_ == Tache.Type.INVENTAIRE:
        Agent.objects.filter(pk=agent.pk).update(inventaire_demande=True)
    doublon = Tache.objects.filter(agent=agent, type=type_, paquet=paquet, statut__in=Tache.STATUTS_OUVERTS)
    if type_ != Tache.Type.MESSAGE and doublon.exists():
        return None
    return Tache.objects.create(agent=agent, type=type_, paquet=paquet, message=message[:500],
                                cree_par=user if getattr(user, "pk", None) else None, deploiement=deploiement)


def _description(t, base_url=None):
    from django.urls import reverse
    d = {"id": t.pk, "type": t.type, "message": t.message}
    p = t.paquet
    if p is not None:
        d.update({"nom": str(p), "methode": p.methode, "identifiant": p.identifiant, "arguments": p.arguments,
                  "script": p.script, "commande_desinstallation": p.commande_desinstallation,
                  "codes_succes": p.codes_acceptes(), "delai_minutes": p.delai_minutes})
        if p.fichier:
            # URL construite à partir de l'adresse par laquelle le poste a joint le serveur (nom + port réels)
            base = (base_url or settings.APP_URL).rstrip("/")
            d.update({"fichier": base + reverse("api_postes_fichier", args=[t.pk]),
                      "nom_fichier": p.fichier.name.rsplit("/", 1)[-1], "sha256": p.sha256})
        if p.raccourci_bureau and t.type in (Tache.Type.INSTALLER, Tache.Type.DESINSTALLER, Tache.Type.SCRIPT):
            # l'agent cherche le programme dans le registre (DisplayIcon / InstallLocation) si la cible est vide
            d["raccourci"] = {"nom": p.raccourci_nom or p.nom, "cible": p.raccourci_cible,
                              "recherche": p.logiciel.nom if p.logiciel_id else p.nom}
    return d


def taches_a_transmettre(agent, base_url=None):
    if agent.statut != Agent.Statut.ACTIF:
        return []
    maintenant = timezone.now()
    with transaction.atomic():
        taches = list(Tache.objects.select_for_update(of=("self",)).select_related("paquet")
                      .filter(agent=agent, statut=Tache.Statut.EN_ATTENTE).order_by("date_creation")[:10])
        Tache.objects.filter(pk__in=[t.pk for t in taches]).update(statut=Tache.Statut.ENVOYEE, date_envoi=maintenant)
    return [_description(t, base_url) for t in taches]


def enregistrer_resultat(agent, tache_id, donnees):
    from inventaire.models import InstallationLogiciel
    t = Tache.objects.select_related("paquet").filter(agent=agent, pk=tache_id).first()
    if t is None:
        return False
    if t.statut not in Tache.STATUTS_OUVERTS + [Tache.Statut.EXPIREE]:
        return True  # déjà traitée (ex. renvoi après coupure réseau)
    reussie = bool(donnees.get("reussie"))
    code = donnees.get("code_retour")
    code = int(code) if isinstance(code, (int, float)) or str(code).lstrip("-").isdigit() else None
    sortie = _texte(donnees.get("sortie"), 10**7)[-TAILLE_MAX_SORTIE:]
    statut = Tache.Statut.REUSSIE if reussie else Tache.Statut.ECHEC
    Tache.objects.filter(pk=t.pk).update(statut=statut, code_retour=code, sortie=sortie, date_fin=timezone.now())
    p = t.paquet
    if reussie and p is not None and p.logiciel_id and agent.equipement_id:
        if t.type == Tache.Type.INSTALLER:
            InstallationLogiciel.objects.update_or_create(
                equipement=agent.equipement, logiciel=p.logiciel,
                defaults={"version": p.version[:50], "date_installation": timezone.localdate()})
        elif t.type == Tache.Type.DESINSTALLER:
            InstallationLogiciel.objects.filter(equipement=agent.equipement, logiciel=p.logiciel).delete()
    if reussie and t.type in (Tache.Type.INSTALLER, Tache.Type.DESINSTALLER):
        Agent.objects.filter(pk=agent.pk).update(inventaire_demande=True)
    return True


# ---------------------------------------------------------------------------
# Déploiements
# ---------------------------------------------------------------------------
def postes_cibles(deploiement):
    filtre = Q(pk__in=deploiement.agents.values("pk"))
    for e in deploiement.entites.all():
        filtre |= Q(entite__chemin__startswith=e.chemin)
    return Agent.objects.filter(filtre, statut=Agent.Statut.ACTIF, os=deploiement.paquet.os).distinct()


def _type_tache(deploiement):
    return Tache.Type.DESINSTALLER if deploiement.action == Deploiement.Action.DESINSTALLER else (
        Tache.Type.SCRIPT if deploiement.paquet.methode in Paquet.METHODES_SCRIPT else Tache.Type.INSTALLER)


# Une tâche compte pour l'avancement si elle correspond au paquet et à l'action actuels du déploiement
# (après modification d'un déploiement lancé, les tâches de l'ancien paquet ne comptent plus).
Q_TACHE_ACTUELLE = Q(paquet=F("deploiement__paquet")) & (
    Q(deploiement__action=Deploiement.Action.DESINSTALLER, type=Tache.Type.DESINSTALLER)
    | Q(deploiement__action=Deploiement.Action.INSTALLER, type__in=[Tache.Type.INSTALLER, Tache.Type.SCRIPT]))


def filtrer_courantes(qs):
    """Garde la dernière tâche actuelle de chaque poste (les relances remplacent les tentatives précédentes)."""
    derniere = Tache.objects.filter(Q_TACHE_ACTUELLE, deploiement=OuterRef("deploiement"),
                                    agent=OuterRef("agent")).order_by("-date_creation", "-pk").values("pk")[:1]
    return qs.filter(Q_TACHE_ACTUELLE, pk=Subquery(derniere))


def taches_courantes(deploiement):
    return filtrer_courantes(deploiement.taches.all())


STATUTS_ECHEC = [Tache.Statut.ECHEC, Tache.Statut.EXPIREE]
A_RELANCER = STATUTS_ECHEC + [Tache.Statut.ANNULEE]


def postes_a_lancer(deploiement):
    """Postes ciblés sans tâche, ou dont la dernière tâche a échoué, expiré ou été annulée."""
    courantes = dict(taches_courantes(deploiement).values_list("agent_id", "statut")) if deploiement.pk else {}
    return [a for a in postes_cibles(deploiement) if courantes.get(a.pk) in (None, *A_RELANCER)]


@transaction.atomic
def lancer_deploiement(deploiement, user=None, completer=False):
    """Crée les tâches du déploiement.

    Premier lancement : tous les postes ciblés. Déjà lancé : rien, sauf `completer=True` (bouton « Lancer » /
    action « Lancer maintenant ») qui relance sur tous les postes ciblés qui ne sont ni réussis ni en cours :
    nouveaux postes, échecs, expirés, annulés. La date de lancement passe alors à maintenant."""
    if deploiement.date_lancement and not completer:
        return 0
    n = 0
    for agent in postes_a_lancer(deploiement):
        if creer_tache(agent, _type_tache(deploiement), deploiement.paquet, user=user or deploiement.created_by,
                       deploiement=deploiement):
            n += 1
    maintenant = timezone.now()
    maj = {}
    if not deploiement.date_lancement or n:
        maj["date_lancement"] = maintenant
    if deploiement.date_planifiee and deploiement.date_planifiee > maintenant:
        maj["date_planifiee"] = maintenant  # lancé avant la date prévue : la planification est consommée
    if maj:
        Deploiement.objects.filter(pk=deploiement.pk).update(**maj)
        for k, v in maj.items():
            setattr(deploiement, k, v)
    return n


def lancer_maintenant(deploiement, user=None):
    """Lance tout de suite (même si une date est planifiée) ; déjà lancé : relance sur les postes non réussis."""
    return lancer_deploiement(deploiement, user, completer=True)


def relancer_echecs(deploiement, user=None, taches=None, statuts=None):
    """Recrée une tâche pour les postes dont la dernière tentative est en échec ou expirée (tous, ou `taches`)."""
    qs = taches_courantes(deploiement).filter(statut__in=statuts or STATUTS_ECHEC).select_related("agent", "paquet")
    if taches is not None:
        qs = qs.filter(pk__in=[t.pk for t in taches])
    n = 0
    for t in qs:
        if creer_tache(t.agent, t.type, t.paquet, user=user, deploiement=deploiement):
            n += 1
    if n:
        Deploiement.objects.filter(pk=deploiement.pk).update(date_lancement=timezone.now())
    return n


def appliquer_modifications(deploiement, user=None):
    """Après modification d'un déploiement déjà lancé :
    - annule les tâches en attente devenues inutiles (poste retiré de la cible, autre paquet ou autre action) ;
    - crée les tâches des postes ciblés qui n'en ont pas encore pour le paquet et l'action actuels.
    Les échecs ne sont pas relancés (bouton « Relancer »). Retourne (créées, annulées)."""
    if not deploiement.date_lancement:
        return 0, 0
    cibles = set(postes_cibles(deploiement).values_list("pk", flat=True))
    actuelles = deploiement.taches.filter(Q_TACHE_ACTUELLE)
    annulees = deploiement.taches.filter(statut=Tache.Statut.EN_ATTENTE).filter(
        ~Q(pk__in=actuelles.values("pk")) | ~Q(agent_id__in=cibles)).update(
        statut=Tache.Statut.ANNULEE, date_fin=timezone.now(), sortie="Annulée : déploiement modifié.")
    deja = set(actuelles.values_list("agent_id", flat=True))
    creees = 0
    for agent in postes_cibles(deploiement).exclude(pk__in=deja):
        if creer_tache(agent, _type_tache(deploiement), deploiement.paquet, user=user or deploiement.created_by,
                       deploiement=deploiement):
            creees += 1
    if creees:
        Deploiement.objects.filter(pk=deploiement.pk).update(date_lancement=timezone.now())
    return creees, annulees


# Codes de retour de Windows Installer (msiexec) les plus fréquents, expliqués dans l'avancement par poste
CODES_MSI = {
    1601: "Service Windows Installer inaccessible sur le poste.",
    1602: "Installation annulée.",
    1603: "Erreur fatale pendant l'installation (voir le journal MSI dans la sortie).",
    1605: "Produit non installé (désinstallation sans objet).",
    1612: "Source d'installation introuvable.",
    1618: "Une autre installation est déjà en cours sur le poste : relancer plus tard.",
    1619: "Fichier MSI illisible ou corrompu.",
    1620: "Fichier invalide : ce n'est pas un package Windows Installer (MSI).",
    1625: "Installation interdite par une stratégie de groupe (GPO).",
    1633: "Package non pris en charge par ce type de processeur : MSI prévu pour une autre architecture "
          "(ARM64, x86/x64…) que celle du poste. Téléchargez la version x64 de l'installateur.",
    1638: "Une autre version de ce produit est déjà installée : la désinstaller ou utiliser la mise à jour.",
    1639: "Argument de ligne de commande invalide (vérifier les arguments d'installation du paquet).",
    1641: "Installé ; le poste redémarre pour terminer.",
    3010: "Installé ; un redémarrage du poste est nécessaire pour terminer.",
}


def expliquer_code(tache):
    """Explication lisible d'un code de retour d'installation (MSI), ou chaîne vide."""
    if tache.code_retour is None or not tache.paquet_id:
        return ""
    if tache.paquet.methode != Paquet.Methode.MSI and tache.code_retour not in (1618, 1641, 3010):
        return ""
    return CODES_MSI.get(tache.code_retour, "")


def annuler_en_attente(deploiement):
    """Annule les tâches pas encore transmises aux postes."""
    return deploiement.taches.filter(statut=Tache.Statut.EN_ATTENTE).update(statut=Tache.Statut.ANNULEE,
                                                                            date_fin=timezone.now())


class EtatDeploiement:
    """Avancement global calculé sur la dernière tentative de chaque poste."""
    PLANIFIE, A_LANCER, AUCUN_POSTE, EN_COURS, TERMINE, TERMINE_ECHECS, ANNULE = (
        "planifie", "a_lancer", "aucun", "en_cours", "termine", "echecs", "annule")
    LIBELLES = {PLANIFIE: "Planifié", A_LANCER: "Pas encore lancé", AUCUN_POSTE: "Aucun poste ciblé",
                EN_COURS: "En cours", TERMINE: "Terminé", TERMINE_ECHECS: "Terminé avec échecs", ANNULE: "Annulé"}

    def __init__(self, deploiement):
        d = deploiement
        compte = {}
        for s in taches_courantes(d).values_list("statut", flat=True) if d.pk else []:
            compte[s] = compte.get(s, 0) + 1
        S = Tache.Statut
        self.attente = compte.get(S.EN_ATTENTE, 0)
        self.transmises = compte.get(S.ENVOYEE, 0)
        self.reussies = compte.get(S.REUSSIE, 0)
        self.echecs = compte.get(S.ECHEC, 0) + compte.get(S.EXPIREE, 0)
        self.annulees = compte.get(S.ANNULEE, 0)
        self.total = sum(compte.values())
        self.terminees = self.reussies + self.echecs
        utiles = self.total - self.annulees
        self.pourcentage = round(100 * self.terminees / utiles) if utiles else 0
        self.pct_reussies = round(100 * self.reussies / self.total) if self.total else 0
        self.pct_echecs = round(100 * self.echecs / self.total) if self.total else 0
        self.pct_transmises = round(100 * self.transmises / self.total) if self.total else 0
        self.pct_attente = round(100 * self.attente / self.total) if self.total else 0
        if not d.date_lancement:
            self.code = self.PLANIFIE if d.date_planifiee and d.date_planifiee > timezone.now() else self.A_LANCER
        elif not self.total:
            self.code = self.AUCUN_POSTE
        elif self.attente or self.transmises:
            self.code = self.EN_COURS
        elif self.echecs:
            self.code = self.TERMINE_ECHECS
        elif self.reussies:
            self.code = self.TERMINE
        else:
            self.code = self.ANNULE
        self.libelle = self.LIBELLES[self.code]
        self.en_cours = self.code == self.EN_COURS


def lancer_deploiements_planifies():
    n = 0
    for d in Deploiement.objects.filter(date_lancement__isnull=True, date_planifiee__lte=timezone.now()):
        n += lancer_deploiement(d)
    return n


def expirer_taches():
    maintenant = timezone.now()
    n = Tache.objects.filter(statut=Tache.Statut.EN_ATTENTE, date_creation__lt=maintenant - timedelta(days=7)).update(
        statut=Tache.Statut.EXPIREE, date_fin=maintenant, sortie="Le poste ne s'est pas connecté pendant 7 jours.")
    for t in Tache.objects.filter(statut=Tache.Statut.ENVOYEE).select_related("paquet"):
        delai = (t.paquet.delai_minutes if t.paquet else 15) + 60
        if t.date_envoi and maintenant - t.date_envoi > timedelta(minutes=delai):
            Tache.objects.filter(pk=t.pk).update(statut=Tache.Statut.EXPIREE, date_fin=maintenant,
                                                 sortie="Aucun résultat reçu du poste dans le délai imparti.")
            n += 1
    return n


def purger_releves():
    limite = timezone.now() - timedelta(days=settings.POSTES_RETENTION_JOURS)
    return Releve.objects.filter(date__lt=limite).delete()[0]
