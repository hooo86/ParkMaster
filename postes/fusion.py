"""Fusion d'un poste supervisé (agent) avec un équipement saisi dans l'inventaire.

Quand le rattachement automatique échoue (n° de série « bouche-trou », poste renommé, MAC inconnue…), le technicien
choisit l'équipement, compare champ par champ les valeurs de l'inventaire et celles remontées par l'agent, garde
les bonnes, puis lie les deux. Un équipement déjà lié à un autre poste en est détaché ; l'historique de
l'équipement et le journal d'audit gardent la trace de la fusion.
"""
from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q
from django.shortcuts import get_object_or_404, redirect, render

from core.permissions import filtrer_perimetre, gestion_requise
from inventaire.configuration import architecture_normalisee, disques_de, ecrire_disques, resume_stockage
from inventaire.models import Equipement, Famille, HistoriqueEquipement
from . import services
from .acces import peut_acceder
from .models import Agent

# (clé, libellé) des champs comparés. Le nom d'hôte de la fiche (ex. nom GLPI) n'est pas comparé : il est
# conservé, et le nom réseau du poste va dans « nom NetBIOS ».
CHAMPS = [("nom_netbios", "Nom NetBIOS"), ("modele", "Marque et modèle"), ("numero_serie", "N° de série"),
          ("adresse_ip", "Adresse IP"), ("adresse_mac", "Adresse MAC"), ("CPU", "Processeur"), ("RAM", "Mémoire"),
          ("Disque", "Stockage"), ("OS", "Système d'exploitation"), ("Architecture", "Architecture")]
CARACTERISTIQUES = {"CPU", "RAM", "Disque", "OS", "Architecture"}


def valeurs_poste(agent):
    """Valeurs connues par l'agent, sous la forme de l'inventaire."""
    inv = agent.inventaire or {}
    cartes = [c for c in inv.get("reseau") or [] if isinstance(c, dict) and c.get("mac")]
    disques = [d for d in inv.get("disques") or [] if isinstance(d, dict) and d.get("taille_go")]
    serie = agent.numero_serie or str(inv.get("numero_serie") or "")
    return {
        "numero_serie": serie.strip() if services.serie_exploitable(serie) else "",
        "nom_netbios": agent.hostname or "",
        "modele": " ".join(x for x in (services.marque_usuelle(inv.get("fabricant")),
                                        str(inv.get("modele") or "").strip()) if x)
        if services.marque_usuelle(inv.get("fabricant")) and str(inv.get("modele") or "").strip().lower()
        not in services.MODELES_BIDON else "",
        "adresse_ip": str(agent.adresse_ip or ""),
        "adresse_mac": str(cartes[0]["mac"])[:17] if cartes else "",
        "CPU": str(inv.get("processeur") or ""),
        "RAM": f"{inv['ram_go']} Go" if inv.get("ram_go") else "",
        "Disque": resume_stockage(services.stockage_depuis_inventaire(inv)),
        "OS": str(inv.get("os") or agent.os_version or ""),
        "Architecture": architecture_normalisee(inv.get("architecture")),
    }


def valeurs_equipement(e):
    carac = e.caracteristiques or {}
    v = {cle: str((carac.get(cle) if cle in CARACTERISTIQUES else getattr(e, cle)) or "")
         for cle, _ in CHAMPS if cle != "modele"}
    v["modele"] = str(e.modele) if e.modele_id else ""
    v["Disque"] = resume_stockage(disques_de(carac))
    return v


def _verifier(request):
    if not peut_acceder(request.user):
        raise PermissionDenied


def _agents(user):
    qs = Agent.objects.exclude(statut=Agent.Statut.REVOQUE).select_related("entite", "equipement")
    return qs if user.est_super_admin else filtrer_perimetre(qs, user)


def _equipements(user):
    qs = (Equipement.objects.filter(categorie__famille__in=[Famille.POSTE, Famille.SERVEUR])
          .exclude(statut=Equipement.Statut.REFORME).select_related("entite", "categorie", "modele__marque"))
    return qs if user.est_super_admin else filtrer_perimetre(qs, user)


def _score(v_poste, e):
    """Ressemblance entre un poste et un équipement : sert à proposer les meilleurs candidats en premier."""
    s = 0
    if v_poste["numero_serie"] and (e.numero_serie or "").strip().lower() == v_poste["numero_serie"].lower():
        s += 100
    if v_poste["adresse_mac"] and (e.adresse_mac or "").lower() == v_poste["adresse_mac"].lower():
        s += 60
    h = v_poste["nom_netbios"].lower()
    noms = [x.lower() for x in (e.nom_netbios, e.hostname) if x]
    if h and h in noms:
        s += 50
    elif h and any(h in n or n in h for n in noms):
        s += 20
    if v_poste["adresse_ip"] and str(e.adresse_ip or "") == v_poste["adresse_ip"]:
        s += 15
    return s


@gestion_requise
def approuver(request, pk):
    from django.http import HttpResponseNotAllowed
    from django.utils.http import url_has_allowed_host_and_scheme
    if request.method != "POST":
        return HttpResponseNotAllowed(["POST"])
    if not services.peut_approuver(request.user):
        raise PermissionDenied
    agent = get_object_or_404(_agents(request.user), pk=pk)
    if services.approuver(agent):
        messages.success(request, f"Poste {agent.hostname} approuvé : il recevra ses tâches à son prochain contact.")
    suivant = request.POST.get("suivant") or ""
    if suivant and url_has_allowed_host_and_scheme(suivant, allowed_hosts={request.get_host()}):
        return redirect(suivant)
    return redirect("admin:postes_agent_change", agent.pk)


@gestion_requise
def choisir_equipement(request, pk):
    """Étape 1 depuis un poste : choix de l'équipement (meilleurs candidats d'abord, recherche libre)."""
    _verifier(request)
    agent = get_object_or_404(_agents(request.user), pk=pk)
    v = valeurs_poste(agent)
    q = (request.GET.get("q") or "").strip()
    qs = _equipements(request.user)
    if q:
        qs = qs.filter(Q(code_inventaire__icontains=q) | Q(numero_serie__icontains=q) | Q(hostname__icontains=q)
                       | Q(modele__reference__icontains=q) | Q(modele__marque__nom__icontains=q)
                       | Q(entite__nom__icontains=q))
        candidats = list(qs[:60])
    else:
        filtre = Q(pk__in=[])
        if v["numero_serie"]:
            filtre |= Q(numero_serie__iexact=v["numero_serie"])
        if v["adresse_mac"]:
            filtre |= Q(adresse_mac__iexact=v["adresse_mac"])
        if v["nom_netbios"]:
            filtre |= Q(hostname__icontains=v["nom_netbios"]) | Q(nom_netbios__iexact=v["nom_netbios"])
        if v["adresse_ip"]:
            filtre |= Q(adresse_ip=v["adresse_ip"])
        candidats = list(qs.filter(filtre)[:30])
        if agent.entite_id:  # puis les postes de la même entité qui ne sont pas encore supervisés
            deja = {e.pk for e in candidats}
            candidats += [e for e in qs.filter(entite=agent.entite, agent__isnull=True)[:40] if e.pk not in deja]
    lignes = sorted(((e, _score(v, e)) for e in candidats), key=lambda x: -x[1])
    return render(request, "postes/fusion_choix.html", {"agent": agent, "valeurs": v, "lignes": lignes, "q": q,
                                                         "sens": "equipement"})


@gestion_requise
def choisir_poste(request, pk):
    """Étape 1 depuis un équipement : choix du poste supervisé (non lié en priorité)."""
    _verifier(request)
    e = get_object_or_404(_equipements(request.user), pk=pk)
    q = (request.GET.get("q") or "").strip()
    qs = _agents(request.user)
    if q:
        qs = qs.filter(Q(hostname__icontains=q) | Q(numero_serie__icontains=q) | Q(utilisateur_connecte__icontains=q))
    agents = list(qs.order_by("equipement_id", "hostname")[:200])
    lignes = sorted(((a, _score(valeurs_poste(a), e) + (5 if not a.equipement_id else 0)) for a in agents),
                    key=lambda x: -x[1])[:60]
    return render(request, "postes/fusion_choix.html", {"equipement": e, "lignes": lignes, "q": q, "sens": "poste"})


@gestion_requise
def fusionner(request, pk, equipement_pk):
    """Étape 2 : comparaison champ par champ puis fusion."""
    _verifier(request)
    agent = get_object_or_404(_agents(request.user), pk=pk)
    e = get_object_or_404(_equipements(request.user), pk=equipement_pk)
    vp, ve = valeurs_poste(agent), valeurs_equipement(e)
    autre_agent = Agent.objects.filter(equipement=e).exclude(pk=agent.pk).first()
    if request.method == "POST":
        with transaction.atomic():
            avant = dict(ve)
            carac = dict(e.caracteristiques or {})
            for cle, _ in CHAMPS:
                if request.POST.get(f"choix_{cle}") != "poste" or not vp[cle]:
                    continue
                if cle == "Disque":
                    ecrire_disques(carac, services.stockage_depuis_inventaire(agent.inventaire or {}))
                elif cle in CARACTERISTIQUES:
                    carac[cle] = vp[cle]
                elif cle == "modele":
                    m = services.modele_depuis_inventaire(agent.inventaire or {}, e.categorie)
                    if m:
                        e.modele = m
                else:
                    setattr(e, cle, vp[cle] or None if cle == "adresse_ip" else vp[cle])
            e.caracteristiques = carac
            e.nom_netbios = agent.hostname or e.nom_netbios   # toujours le nom réseau du poste ; le nom d'hôte est gardé
            if not e.hostname:
                e.hostname = agent.hostname or ""
            e.save()
            if autre_agent:  # un équipement ne peut être lié qu'à un seul poste supervisé
                Agent.objects.filter(pk=autre_agent.pk).update(equipement=None)
            agent.equipement, agent.entite = e, e.entite
            agent.save(update_fields=["equipement", "entite", "updated_at"])
            if request.POST.get("approuver") and agent.statut == Agent.Statut.EN_ATTENTE and services.peut_approuver(request.user):
                services.approuver(agent)
            apres = valeurs_equipement(e)
            HistoriqueEquipement.objects.create(
                equipement=e, type_evenement=HistoriqueEquipement.Type.MODIFICATION, utilisateur=request.user,
                description=f"Fusionné avec le poste supervisé {agent.hostname}"
                            + (f" (détaché de {autre_agent.hostname})" if autre_agent else ""),
                donnees_avant={k: v for k, v in avant.items() if apres.get(k) != v},
                donnees_apres={k: v for k, v in apres.items() if avant.get(k) != v})
            services._rapprocher_logiciels(agent)
        messages.success(request, f"Le poste supervisé {agent.hostname} est fusionné avec {e.code_inventaire} : "
                                  "l'agent mettra désormais cette fiche à jour à chaque inventaire.")
        return redirect("equipement_detail", pk=e.pk)
    lignes = []
    for cle, libelle in CHAMPS:
        # par défaut : la valeur remontée par le poste (à jour) si elle existe, sinon celle de l'inventaire
        prendre_poste = bool(vp[cle]) and (vp[cle] != ve[cle])
        lignes.append({"cle": cle, "libelle": libelle, "equipement": ve[cle], "poste": vp[cle],
                       "identiques": vp[cle] == ve[cle], "poste_par_defaut": prendre_poste})
    return render(request, "postes/fusion_comparaison.html", {
        "agent": agent, "e": e, "lignes": lignes, "autre_agent": autre_agent,
        "change_entite": agent.entite_id and agent.entite_id != e.entite_id,
        "a_approuver": agent.statut == Agent.Statut.EN_ATTENTE,
        "peut_approuver": services.peut_approuver(request.user)})
