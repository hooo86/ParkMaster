"""Espace ParcMaster (équipes informatiques) : tableau de bord, inventaire, fiche équipement, tickets."""
import csv
import math
from collections import OrderedDict
from datetime import timedelta

from django.contrib import messages
from django.views.decorators.http import require_POST
from django.contrib.auth import get_user_model
from django.core.paginator import Paginator
from django.db.models import Count, Exists, F, OuterRef, Q, Sum
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone

from core.permissions import filtrer_perimetre, gestion_requise
from core.models import Entite
from inventaire.models import Equipement, Famille, HistoriqueEquipement, InstallationLogiciel, Licence, LicenceAttribution
from operations.models import Affectation, AffectationBeneficiaire
from support.models import Priorite, Ticket
from postes.acces import peut_acceder as peut_acceder_poste
from postes.services import peut_approuver as peut_approuver_poste
from . import recherche_equipements

S = Equipement.Statut
AMORTISSEMENT_MOIS = 36

ICONES_FAMILLE = {Famille.POSTE: "computer", Famille.ECRAN: "desktop_windows", Famille.IMPRIMANTE: "print",
                  Famille.PERIPHERIQUE: "keyboard", Famille.RESEAU: "router",
                  Famille.SERVEUR: "dns", Famille.TELEPHONIE: "smartphone", Famille.AUTRE: "devices"}
CHIP_STATUT = {S.EN_STOCK: "info", S.AFFECTE: "succes", S.PRETE: "nuit", S.EN_TRANSIT: "alerte",
               S.EN_REPARATION: "alerte", S.EN_PANNE: "erreur", S.REFORME: "neutre"}
LIBELLE_STATUT = {S.AFFECTE: "En service"}
CHIP_PRIORITE = {Priorite.CRITIQUE: "erreur", Priorite.HAUTE: "alerte", Priorite.NORMALE: "info", Priorite.BASSE: "neutre"}
COULEURS = ["#00685F", "#1D6FD8", "#D04425", "#4C607A", "#D97706", "#BCC9C6"]


def admin_url(nom, *args, query=""):
    return reverse(f"admin:{nom}", args=args) + (f"?{query}" if query else "")


def initiales(u):
    if u is None:
        return "?"
    nom = (u.get_full_name() or u.username).split()
    return "".join(p[0] for p in nom[:2]).upper()


def montant(v):
    return f"{int(v or 0):,}".replace(",", " ") + " DA"


def montant_court(v):
    v = float(v or 0)
    for seuil, suffixe in ((1e9, " Md"), (1e6, " M"), (1e3, " k")):
        if v >= seuil:
            return f"{v / seuil:.1f}".rstrip("0").rstrip(".").replace(".", ",") + suffixe + " DA"
    return f"{int(v)} DA"


def _equipements(user):
    return filtrer_perimetre(Equipement.objects.all(), user)


def _tickets(user):
    qs = Ticket.objects.all()
    return qs if user.est_super_admin else qs.filter(Q(entite__in=filtrer_perimetre(Entite.objects.all(), user, "pk")) |
                                                     Q(assigne_a=user))


def _annoter_statut(e):
    e.chip = CHIP_STATUT.get(e.statut, "neutre")
    e.statut_libelle = LIBELLE_STATUT.get(e.statut, e.get_statut_display())
    e.icone = ICONES_FAMILLE.get(e.categorie.famille, "devices")
    return e


def _beneficiaires(equipements):
    """{equipement_id: utilisateur principal} pour les affectations en cours."""
    lignes = (AffectationBeneficiaire.objects
              .filter(affectation__lignes__equipement__in=equipements, affectation__lignes__actif=True,
                      affectation__statut=Affectation.Statut.ACTIVE)
              .select_related("utilisateur").annotate(eq=F("affectation__lignes__equipement"))
              .order_by("-principal"))
    res = {}
    for l in lignes:
        res.setdefault(l.eq, l.utilisateur)
    return res


# ---------------------------------------------------------------------------
# Tableau de bord
# ---------------------------------------------------------------------------
@gestion_requise
def tableau_de_bord(request):
    user = request.user
    aujourd_hui = timezone.localdate()
    maintenant = timezone.now()
    eqs = _equipements(user)
    actifs = eqs.exclude(statut=S.REFORME)
    nb_actifs = actifs.count()
    tickets = _tickets(user)
    ouverts = tickets.filter(statut__in=Ticket.STATUTS_OUVERTS)
    hors_service = actifs.filter(statut__in=[S.EN_PANNE, S.EN_REPARATION]).count()
    dispo = round(100 * (nb_actifs - hors_service) / nb_actifs, 1) if nb_actifs else 100

    kpis = {
        "actifs": nb_actifs,
        "actifs_mois": actifs.filter(created_at__date__gte=aujourd_hui.replace(day=1)).count(),
        "tickets": ouverts.count(),
        "tickets_semaine": tickets.filter(created_at__gte=maintenant - timedelta(days=7)).count(),
        "garanties": actifs.filter(fin_garantie__range=(aujourd_hui, aujourd_hui + timedelta(days=90))).count(),
        "garanties_30": actifs.filter(fin_garantie__range=(aujourd_hui, aujourd_hui + timedelta(days=30))).count(),
        "dispo": dispo, "dispo_ok": nb_actifs - hors_service,
    }

    # Cycle de vie
    etapes = []
    for libelle, statuts, fond in [("En stock", [S.EN_STOCK], "fond-info"),
                                   ("Déployé", [S.AFFECTE, S.PRETE], "fond-nuit"),
                                   ("En transit", [S.EN_TRANSIT], "fond-primaire"),
                                   ("Maintenance", [S.EN_REPARATION, S.EN_PANNE], "fond-alerte"),
                                   ("Fin de vie", [S.REFORME], "fond-secondaire")]:
        qs = eqs.filter(statut__in=statuts)
        agg = qs.aggregate(n=Count("id"), v=Sum("valeur_acquisition"))
        top = (qs.values("modele__marque__nom", "modele__reference", "categorie__libelle")
               .annotate(n=Count("id")).order_by("-n")[:2])
        lignes = [{"nom": (f"{t['modele__marque__nom']} {t['modele__reference']}" if t["modele__reference"]
                           else t["categorie__libelle"]), "n": t["n"]} for t in top]
        etapes.append({"libelle": libelle, "n": agg["n"], "valeur": montant(agg["v"]), "valeur_courte": montant_court(agg["v"]), "fond": fond, "lignes": lignes,
                       "url": reverse("equipement_liste") + "?" + "&".join(f"statut={s}" for s in statuts)})

    # Valeur du parc et acquisitions de l'année
    valeur_parc = actifs.aggregate(v=Sum("valeur_acquisition"))["v"] or 0
    annee = actifs.filter(date_acquisition__year=aujourd_hui.year)
    par_mois = dict(annee.values_list("date_acquisition__month").annotate(v=Sum("valeur_acquisition")))
    vmax = max([v or 0 for v in par_mois.values()] + [1])
    mois = []
    for i, lettre in enumerate("JFMAMJJASOND", start=1):
        v = par_mois.get(i) or 0
        mois.append({"lettre": lettre, "pct": round(100 * v / vmax) if v else 0, "valeur": montant(v),
                     "classe": "courant" if i == aujourd_hui.month else ("futur" if i > aujourd_hui.month else "")})
    sous_garantie = actifs.filter(fin_garantie__gte=aujourd_hui).count()
    couverture = round(100 * sous_garantie / nb_actifs) if nb_actifs else 0
    # Arc de jauge : demi-cercle de rayon 55 centré en (70, 70)
    angle = math.pi * (1 - couverture / 100)
    jauge = {"x": round(70 + 55 * math.cos(angle), 1), "y": round(70 - 55 * math.sin(angle), 1)}
    finance = {"valeur": montant(valeur_parc), "annee": aujourd_hui.year,
               "acquis": montant(annee.aggregate(v=Sum("valeur_acquisition"))["v"]), "nb_acquis": annee.count(),
               "couverture": couverture, "sous_garantie": sous_garantie, "jauge": jauge, "mois": mois}

    # Répartition du parc
    rep = list(actifs.values("categorie__famille").annotate(n=Count("id")).order_by("-n"))
    familles = dict(Famille.choices)
    debut, parts = 0, []
    for i, r in enumerate(rep):
        pct = round(100 * r["n"] / nb_actifs) if nb_actifs else 0
        parts.append({"libelle": familles.get(r["categorie__famille"], "Autre"), "n": r["n"], "pct": pct,
                      "couleur": COULEURS[i % len(COULEURS)], "decalage": -debut,
                      "url": reverse("equipement_liste") + f"?famille={r['categorie__famille']}"})
        debut += pct

    # Interventions de l'équipe (30 derniers jours)
    depuis = maintenant - timedelta(days=30)
    resolus = (tickets.filter(date_resolution__gte=depuis, assigne_a__isnull=False)
               .values("assigne_a").annotate(n=Count("id"), dans_sla=Count("id", filter=Q(date_resolution__lte=F("date_echeance"))
                                                                         | Q(date_echeance__isnull=True)))
               .order_by("-n")[:4])
    from comptes.models import Utilisateur
    techs = {u.pk: u for u in Utilisateur.objects.filter(pk__in=[r["assigne_a"] for r in resolus])}
    nmax = max([r["n"] for r in resolus] + [1])
    equipe = [{"u": techs[r["assigne_a"]], "initiales": initiales(techs[r["assigne_a"]]), "n": r["n"],
               "sla": round(100 * r["dans_sla"] / r["n"]), "pct": round(100 * r["n"] / nmax),
               "couleur": COULEURS[i % 3]} for i, r in enumerate(resolus)]

    return render(request, "gestion/tableau_de_bord.html", {
        "kpis": kpis, "etapes": etapes, "finance": finance, "parts": parts, "equipe": equipe,
        "echeances": _echeances(user, tickets, eqs), "page": "accueil"})


def _echeances(user, tickets, eqs):
    """Ce qui demande une action prochainement, trié par urgence."""
    aujourd_hui = timezone.localdate()
    maintenant = timezone.now()
    items = []
    for t in (tickets.filter(statut__in=Ticket.STATUTS_OUVERTS, date_echeance__lte=maintenant + timedelta(days=1))
              .order_by("date_echeance")[:3]):
        en_retard = t.date_echeance < maintenant
        items.append({"quand": timezone.localtime(t.date_echeance).strftime("%H:%M") if not en_retard else "Retard",
                      "titre": f"{t.numero} – {t.titre}", "detail": "SLA dépassé" if en_retard else "Échéance SLA",
                      "icone": "confirmation_number", "couleur": "t-alerte" if en_retard else "t-primaire",
                      "url": reverse("ticket_detail", args=[t.pk]), "ordre": 0 if en_retard else 1})
    licences = filtrer_perimetre(Licence.objects.all(), user)
    for l in licences.filter(date_expiration__range=(aujourd_hui, aujourd_hui + timedelta(days=30))).select_related("logiciel")[:3]:
        items.append({"quand": l.date_expiration.strftime("%d/%m"), "titre": f"Licence {l}",
                      "detail": f"{l.nb_postes} poste(s) – expire dans {l.jours_restants} j", "icone": "verified_user",
                      "couleur": "t-primaire", "url": admin_url("inventaire_licence_change", l.pk), "ordre": 2})
    from internet.models import ConnexionInternet
    lignes = filtrer_perimetre(ConnexionInternet.objects.filter(
        statut=ConnexionInternet.Statut.ACTIVE, date_expiration__lte=aujourd_hui + timedelta(days=15)), user)
    for c in lignes.order_by("date_expiration")[:3]:
        expiree = c.date_expiration < aujourd_hui
        items.append({"quand": "Expiré" if expiree else c.date_expiration.strftime("%d/%m"),
                      "titre": f"Internet {c}",
                      "detail": (f"Abonnement expiré depuis {-c.jours_restants} j" if expiree
                                 else f"Abonnement à payer – expire dans {c.jours_restants} j"),
                      "icone": "router", "couleur": "t-alerte" if expiree or c.jours_restants <= 3 else "t-primaire",
                      "url": admin_url("internet_connexioninternet_change", c.pk), "ordre": 0 if expiree else 2})
    prets = filtrer_perimetre(Affectation.objects.filter(statut=Affectation.Statut.ACTIVE, date_retour_prevue__isnull=False,
                                                          date_retour_prevue__lte=aujourd_hui + timedelta(days=7)), user)
    for a in prets.order_by("date_retour_prevue")[:3]:
        retard = a.date_retour_prevue < aujourd_hui
        items.append({"quand": a.date_retour_prevue.strftime("%d/%m"), "titre": f"Retour de prêt {a.numero}",
                      "detail": "En retard" if retard else "Retour prévu", "icone": "assignment_return",
                      "couleur": "t-alerte" if retard else "t-info",
                      "url": admin_url("operations_affectation_change", a.pk), "ordre": 0 if retard else 3})
    try:
        from postes.models import AlerteSupervision
        alertes = AlerteSupervision.objects.filter(date_fin__isnull=True).select_related("agent")
        if not user.est_super_admin:
            alertes = filtrer_perimetre(alertes, user, "agent__entite")
        for al in alertes.order_by("-date_debut")[:3]:
            items.append({"quand": timezone.localtime(al.date_debut).strftime("%H:%M"), "titre": al.message,
                          "detail": f"Supervision – {al.get_gravite_display()}", "icone": "monitor_heart",
                          "couleur": "t-alerte" if al.gravite == "CRITIQUE" else "t-info",
                          "url": admin_url("postes_agent_change", al.agent_id), "ordre": 1})
    except ImportError:
        pass
    return sorted(items, key=lambda i: i["ordre"])[:6]


# ---------------------------------------------------------------------------
# Inventaire
# ---------------------------------------------------------------------------
FILTRES_RESUME = OrderedDict([
    ("service", ("En service", [S.AFFECTE, S.PRETE], "check_circle", "t-succes")),
    ("stock", ("En stock", [S.EN_STOCK], "inventory_2", "t-info")),
    ("maintenance", ("En maintenance", [S.EN_REPARATION, S.EN_PANNE], "build", "t-alerte")),
])


# Colonnes de l'inventaire : clé → (libellé, champ de tri ou None)
COLONNES_INVENTAIRE = OrderedDict([
    ("code", ("Identifiant", "code_inventaire")),
    ("modele", ("Équipement & modèle", "modele__reference")),
    ("serie", ("N° de série", "numero_serie")),
    ("categorie", ("Catégorie", "categorie__libelle")),
    ("affectation", ("Affectation", None)),
    ("site", ("Site", "entite__nom")),
    ("localisation", ("Emplacement", "localisation__libelle")),
    ("statut", ("Statut", "statut")),
    ("etat", ("État", "etat")),
    ("garantie", ("Fin garantie", "fin_garantie")),
    ("hostname", ("Nom d'hôte", "hostname")),
    ("netbios", ("Nom NetBIOS", "nom_netbios")),
    ("archi", ("Architecture", "caracteristiques__Architecture")),
    ("ip", ("Adresse IP", "adresse_ip")),
    ("acquisition", ("Acquis le", "date_acquisition")),
    ("valeur", ("Valeur", "valeur_acquisition")),
    ("fournisseur", ("Fournisseur", "fournisseur__nom")),
    ("cpu", ("Processeur", "caracteristiques__CPU")),
    ("ram", ("Mémoire", "caracteristiques__RAM")),
    ("disque", ("Stockage", "caracteristiques__Disque")),
    ("os", ("Système", "caracteristiques__OS")),
])
COLONNES_DEFAUT = ["code", "modele", "categorie", "affectation", "site", "statut", "garantie"]


def _colonnes_choisies(user):
    choix = (getattr(user, "preferences", None) or {}).get("colonnes_inventaire")
    return [c for c in choix if c in COLONNES_INVENTAIRE] if choix else list(COLONNES_DEFAUT)


@gestion_requise
def equipement_colonnes(request):
    """Enregistre les colonnes affichées dans l'inventaire (préférence de l'utilisateur)."""
    if request.method == "POST":
        prefs = dict(request.user.preferences or {})
        if request.POST.get("defaut"):
            prefs.pop("colonnes_inventaire", None)
        else:
            choix = [c for c in COLONNES_INVENTAIRE if c in request.POST.getlist("colonnes")]
            prefs["colonnes_inventaire"] = choix or list(COLONNES_DEFAUT)
        get_user_model().objects.filter(pk=request.user.pk).update(preferences=prefs)
    retour = request.POST.get("retour", "")
    return redirect(reverse("equipement_liste") + (f"?{retour}" if retour else ""))


@gestion_requise
def equipement_liste(request):
    user = request.user
    aujourd_hui = timezone.localdate()
    base = _equipements(user).select_related("categorie", "modele__marque", "entite", "localisation")
    qs = base
    g = request.GET
    statuts = [x for x in g.getlist("statut") if x]  # « Tous statuts » envoie une valeur vide
    if g.get("groupe") in FILTRES_RESUME:
        statuts = FILTRES_RESUME[g["groupe"]][1]
    if statuts:
        qs = qs.filter(statut__in=statuts)
    elif not g.get("reformes"):
        qs = qs.exclude(statut=S.REFORME)
    # Filtre « Catégorie » : une famille entière (« f-ECRAN ») ou une catégorie précise (son identifiant)
    choix_cat = g.get("categorie", "")
    famille = choix_cat[2:] if choix_cat.startswith("f-") else g.get("famille", "")
    if famille:
        qs = qs.filter(categorie__famille=famille)
    if choix_cat.isdigit():
        qs = qs.filter(categorie_id=int(choix_cat))
    if g.get("entite"):
        e = Entite.objects.filter(pk=g["entite"]).first()
        if e:
            qs = qs.filter(entite__chemin__startswith=e.chemin)
    if g.get("garantie"):
        jours = int(g["garantie"]) if g["garantie"].isdigit() else 30
        qs = qs.filter(fin_garantie__range=(aujourd_hui, aujourd_hui + timedelta(days=jours)))
    config_non_vue, pret_en_retard = _filtres_alertes(aujourd_hui)
    if g.get("alerte") == "config":
        qs = qs.filter(Exists(config_non_vue))
    elif g.get("alerte") == "retard":
        qs = qs.filter(Exists(pret_en_retard))
    q = g.get("q", "").strip()
    if q:
        qs = recherche_equipements.rechercher(qs, q)
    qs, nb_avances = recherche_equipements.filtres_avances(qs, g, aujourd_hui)
    # Tri par colonne : ?tri=garantie (croissant) ou ?tri=-garantie (décroissant)
    tri = g.get("tri", "code")
    cle_tri = tri.lstrip("-")
    if cle_tri not in COLONNES_INVENTAIRE or not COLONNES_INVENTAIRE[cle_tri][1]:
        tri, cle_tri = "code", "code"
    champ_tri = COLONNES_INVENTAIRE[cle_tri][1]
    qs = qs.order_by(("-" if tri.startswith("-") else "") + champ_tri, "code_inventaire")

    if g.get("export") == "csv":
        return _export_csv(qs)

    page = Paginator(qs.annotate(alerte_config=Exists(config_non_vue), alerte_retard=Exists(pret_en_retard)), 25
                     ).get_page(g.get("page"))
    benef = _beneficiaires([e.pk for e in page])
    for e in page:
        _annoter_statut(e)
        e.beneficiaire = benef.get(e.pk)
        e.contact_glpi = (e.caracteristiques or {}).get("Utilisateur (GLPI)", "")
        e.garantie_classe = "t-alerte" if e.garantie_expiree or e.garantie_bientot else ""

    actifs = base.exclude(statut=S.REFORME)
    resume = [{"cle": k, "libelle": v[0], "n": actifs.filter(statut__in=v[1]).count(), "icone": v[2], "couleur": v[3],
               "actif": g.get("groupe") == k} for k, v in FILTRES_RESUME.items()]
    resume.append({"cle": "garantie", "libelle": "Garantie < 30 j", "icone": "warning", "couleur": "t-alerte",
                   "n": actifs.filter(fin_garantie__range=(aujourd_hui, aujourd_hui + timedelta(days=30))).count(),
                   "actif": bool(g.get("garantie"))})
    params = g.copy()
    params.pop("page", None)
    params_sans_tri = params.copy()
    params_sans_tri.pop("tri", None)
    choisies = _colonnes_choisies(user)
    colonnes = []
    for c in choisies:
        libelle, champ = COLONNES_INVENTAIRE[c]
        sens = "" if cle_tri != c else ("desc" if tri.startswith("-") else "asc")
        prochain = f"-{c}" if sens == "asc" else c
        colonnes.append({"cle": c, "libelle": libelle, "triable": bool(champ), "sens": sens,
                         "url": f"?{params_sans_tri.urlencode()}{'&' if params_sans_tri else ''}tri={prochain}"})
    from comptes.models import Utilisateur
    recap = _recap_alertes(base, aujourd_hui, config_non_vue, pret_en_retard)
    from core.models import Localisation
    from inventaire.models import Fournisseur, Marque
    avances = {
        "texte": [(c, l, g.get(c, "")) for c, l, _ in recherche_equipements.FILTRES_TEXTE],
        "etats": Equipement.Etat.choices, "garanties": recherche_equipements.GARANTIES,
        "supervision": recherche_equipements.SUPERVISION,
        "marques": Marque.objects.filter(modeles__equipement__in=base).distinct().order_by("nom"),
        "localisations": Localisation.objects.filter(equipement__in=base).select_related("entite").distinct()
        .order_by("entite__nom", "libelle"),
        "fournisseurs": Fournisseur.objects.filter(equipement__in=base).distinct().order_by("nom"),
        "n": nb_avances,
    }
    return render(request, "gestion/equipement_liste.html", {
        "avances": avances, "filtre_actif": bool(nb_avances or q or g.get("categorie") or g.get("entite")
                                                  or statuts or g.get("groupe") or g.get("garantie") or g.get("alerte")),
        "recap": recap, "alerte": g.get("alerte", ""),
        "colonnes": colonnes, "toutes_colonnes": [(k, v[0], k in choisies) for k, v in COLONNES_INVENTAIRE.items()],
        "nb_colonnes": len(colonnes) + 3, "etats": Equipement.Etat.choices,
        "statuts_lot": [(v, l) for v, l in S.choices if v in (S.EN_STOCK, S.EN_REPARATION, S.EN_PANNE)],
        "entites_lot": _entites_arbre(user), "utilisateurs_actifs": Utilisateur.objects.filter(is_active=True)
        .only("username", "first_name", "last_name").order_by("last_name", "first_name")[:3000],
        "page_obj": page, "resume": resume, "total": actifs.count(), "nb_entites": actifs.values("entite").distinct().count(),
        "familles": _familles_et_categories(user), "choix_cat": choix_cat or (f"f-{famille}" if famille else ""), "entites": _entites_arbre(user),
        "statuts": S.choices, "f": g, "statuts_choisis": statuts, "params": params.urlencode(), "page": "equipements",
        "url_ajout": admin_url("inventaire_equipement_add")})


def _filtres_alertes(aujourd_hui):
    """Sous-requêtes (OuterRef = équipement) : changement de configuration à voir, prêt non rendu à temps."""
    from operations.models import AffectationEquipement, Nature
    from postes.models import ChangementConfiguration
    config = ChangementConfiguration.objects.filter(equipement=OuterRef("pk"), vu_le__isnull=True)
    retard = AffectationEquipement.objects.filter(
        equipement=OuterRef("pk"), actif=True, affectation__type=Nature.PROVISOIRE,
        affectation__statut=Affectation.Statut.ACTIVE, affectation__date_retour_prevue__lt=aujourd_hui)
    return config, retard


def _recap_alertes(base, aujourd_hui, config_non_vue, pret_en_retard):
    """Widget de la liste : équipements dont la configuration a changé, prêts en retard."""
    from operations.models import AffectationEquipement, Nature
    from postes.models import ChangementConfiguration
    actifs = base.exclude(statut=S.REFORME)
    n_config = actifs.filter(Exists(config_non_vue)).count()
    n_retard = actifs.filter(Exists(pret_en_retard)).count()
    derniers = (ChangementConfiguration.objects.filter(vu_le__isnull=True, equipement__in=actifs)
                .select_related("equipement").order_by("-date")[:5])
    retards = []
    for l in (AffectationEquipement.objects.filter(
            equipement__in=actifs, actif=True, affectation__type=Nature.PROVISOIRE,
            affectation__statut=Affectation.Statut.ACTIVE, affectation__date_retour_prevue__lt=aujourd_hui)
            .select_related("equipement", "affectation").order_by("affectation__date_retour_prevue")[:5]):
        b = l.affectation.lignes_beneficiaires.order_by("-principal").first()
        retards.append({"e": l.equipement, "aff": l.affectation, "beneficiaire": b.nom if b else "",
                        "jours": (aujourd_hui - l.affectation.date_retour_prevue).days})
    return {"n_config": n_config, "n_retard": n_retard, "derniers": derniers, "retards": retards}


NBSP = chr(0xA0)


def _entites_arbre(user):
    """Entités du périmètre dans l'ordre de l'arborescence, avec un retrait selon le niveau."""
    res = list(filtrer_perimetre(Entite.objects.filter(actif=True), user, "pk").order_by("chemin"))
    base = min((e.chemin.count("/") for e in res), default=0)
    for e in res:
        niveau = e.chemin.count("/") - base
        e.libelle_arbre = NBSP * 3 * niveau + ("└ " if niveau else "") + e.nom
    return res


def _familles_et_categories(user):
    """[(code famille, libellé, [catégories utilisées])] pour le filtre « Catégorie »."""
    utilisees = (_equipements(user).exclude(statut=S.REFORME).values("categorie").annotate(n=Count("id")))
    nombre = {u["categorie"]: u["n"] for u in utilisees}
    from inventaire.models import CategorieEquipement
    res = []
    for code, libelle in Famille.choices:
        cats = [(c, nombre[c.pk]) for c in CategorieEquipement.objects.filter(famille=code, pk__in=nombre).order_by("libelle")]
        if cats:
            res.append((code, libelle, cats))
    return res


def _export_csv(qs):
    r = HttpResponse(content_type="text/csv; charset=utf-8")
    r["Content-Disposition"] = f'attachment; filename="equipements-{timezone.localdate():%Y%m%d}.csv"'
    r.write("﻿")
    w = csv.writer(r, delimiter=";")
    w.writerow(["Code", "Catégorie", "Marque", "Modèle", "N° de série", "Statut", "Entité", "Localisation",
                "Nom d'hôte", "Nom NetBIOS", "Adresse IP", "Date d'acquisition", "Valeur", "Fin de garantie"])
    for e in qs.iterator():
        w.writerow([e.code_inventaire, e.categorie.libelle, e.modele.marque.nom if e.modele else "",
                    e.modele.reference if e.modele else "", e.numero_serie, e.get_statut_display(), e.entite.nom,
                    e.localisation or "", e.hostname, e.nom_netbios, e.adresse_ip or "", e.date_acquisition or "",
                    e.valeur_acquisition or "", e.fin_garantie or ""])
    return r


@gestion_requise
def equipement_detail(request, pk):
    e = get_object_or_404(_equipements(request.user).select_related(
        "categorie", "modele__marque", "entite", "localisation", "fournisseur", "parent"), pk=pk)
    _annoter_statut(e)
    aujourd_hui = timezone.localdate()
    from inventaire.configuration import CONFIG_ORDINATEUR, CLES_CONFIG, disques_de, est_ordinateur, resume_stockage
    carac = {**(e.modele.caracteristiques if e.modele else {}), **(e.caracteristiques or {})}
    config = []
    if est_ordinateur(e):
        for cle, libelle, _ in CONFIG_ORDINATEUR:
            if cle == "Type de disque":
                continue  # le type est indiqué disque par disque dans « Stockage »
            valeur = resume_stockage(disques_de(carac)) if cle == "Disque" else carac.get(cle)
            config.append((libelle, valeur or "—"))
    config_vide = all(v == "—" for _, v in config)
    specs = [(k, v) for k, v in carac.items() if v not in (None, "") and (not config or k not in CLES_CONFIG)]
    specs += [(k, v) for k, v in [("Numéro de série", e.numero_serie), ("Nom d'hôte", e.hostname), ("Nom NetBIOS", e.nom_netbios),
                                  ("Adresse IP", e.adresse_ip), ("Adresse MAC", e.adresse_mac)] if v]
    agent = None
    try:
        agent = e.agent  # poste supervisé (module postes), s'il existe
    except Exception:  # noqa: BLE001 – RelatedObjectDoesNotExist
        pass

    licences = (LicenceAttribution.objects.filter(equipement=e, date_retrait__isnull=True)
                .select_related("licence__logiciel"))
    logiciels = InstallationLogiciel.objects.filter(equipement=e).select_related("logiciel")
    lignes_logiciels = []
    avec_licence = set()
    for a in licences:
        l = a.licence
        avec_licence.add(l.logiciel_id)
        etat = ("erreur", "Expirée") if l.expiree else (("alerte", "Expire bientôt") if l.jours_restants is not None
                                                           and l.jours_restants <= 30 else ("succes", "Conforme"))
        lignes_logiciels.append({"nom": str(l), "editeur": l.logiciel.editeur, "version": "",
                                 "expiration": l.date_expiration, "chip": etat[0], "etat": etat[1]})
    for i in logiciels:
        if i.logiciel_id not in avec_licence:
            lignes_logiciels.append({"nom": str(i.logiciel.nom), "editeur": i.logiciel.editeur, "version": i.version,
                                     "expiration": None, "chip": "neutre", "etat": "Installé"})

    icones = {"CREATION": "add_circle", "AFFECTATION": "assignment_ind", "RESTITUTION": "assignment_return",
              "MOUVEMENT": "local_shipping", "RECEPTION": "inventory", "INTERVENTION": "build",
              "REFORME": "delete", "STATUT": "sync_alt", "MODIFICATION": "edit"}
    historique = [{"icone": icones.get(h.type_evenement, "history"), "titre": h.description,
                   "detail": f"{h.get_type_evenement_display()}" + (f" · {h.utilisateur}" if h.utilisateur else ""),
                   "date": h.date} for h in HistoriqueEquipement.objects.filter(equipement=e).select_related("utilisateur")[:8]]
    tickets = list(e.tickets.select_related("assigne_a").order_by("-created_at")[:5])
    for t in tickets:
        historique.append({"icone": "confirmation_number", "titre": f"Ticket {t.numero} — {t.titre}",
                           "detail": t.get_statut_display() + (f" · {t.assigne_a}" if t.assigne_a else ""),
                           "date": t.created_at, "url": reverse("ticket_detail", args=[t.pk])})
    historique.sort(key=lambda h: h["date"], reverse=True)

    aff = e.affectation_active
    beneficiaire = None
    if aff:
        b = aff.lignes_beneficiaires.select_related("utilisateur").order_by("-principal").first()
        beneficiaire = b.utilisateur if b else None

    amort = None
    if e.date_acquisition:
        mois = (aujourd_hui.year - e.date_acquisition.year) * 12 + aujourd_hui.month - e.date_acquisition.month
        amort = {"pct": max(0, min(100, round(100 * mois / AMORTISSEMENT_MOIS))),
                 "fin": e.date_acquisition.replace(day=1) + timedelta(days=round(AMORTISSEMENT_MOIS * 30.44))}
    from postes.models import ChangementConfiguration, Tache
    changements = list(ChangementConfiguration.objects.filter(equipement=e).order_by("-date")[:8])
    actualisation = None
    if agent:
        t = agent.taches.filter(type=Tache.Type.INVENTAIRE).order_by("-date_creation").first()
        if t and t.statut in Tache.STATUTS_OUVERTS:
            actualisation = t
    return render(request, "gestion/equipement_detail.html", {
        "changements": changements, "nb_changements_non_vus": sum(1 for c in changements if not c.vu_le),
        "actualisation": actualisation, "peut_actualiser": bool(agent and agent.statut == "ACTIF"
                                                               and peut_acceder_poste(request.user)),
        "pret_retard": aff.en_retard if aff else False,
        "jours_retard": (aujourd_hui - aff.date_retour_prevue).days if aff and aff.en_retard else 0,
        "peut_approuver_poste": bool(agent and peut_approuver_poste(request.user)),
        "fusion_poste_possible": bool(e.categorie.famille in (Famille.POSTE, Famille.SERVEUR)
                                      and e.statut != Equipement.Statut.REFORME and peut_acceder_poste(request.user)),
        "acces_distant_possible": bool(agent and agent.os == "WINDOWS" and agent.statut == "ACTIF"
                                       and peut_acceder_poste(request.user)),
        "e": e, "specs": specs, "agent": agent, "logiciels": lignes_logiciels, "nb_licences": len(avec_licence),
        "historique": historique[:10], "aff": aff, "beneficiaire": beneficiaire,
        "initiales": initiales(beneficiaire) if beneficiaire else "", "amort": amort,
        "valeur": montant(e.valeur_acquisition) if e.valeur_acquisition else "—", "page": "equipements",
        "url_modifier": admin_url("inventaire_equipement_change", e.pk),
        "historique_affectations": _historique_affectations(e), "config": config, "config_vide": config_vide,
        "utilisateurs_actifs": _utilisateurs_affectables(request.user, e), "etats": Equipement.Etat.choices,
        "entites_transfert": [x for x in _entites_arbre(request.user) if x.pk != e.entite_id],
        "mouvement_en_cours": e.mouvement_en_cours,
        "disponible": e.statut not in (S.EN_TRANSIT, S.REFORME, S.EN_REPARATION, S.EN_PANNE) and not e.mouvement_en_cours,
        "url_ticket": admin_url("support_ticket_add", query=f"equipements={e.pk}&entite={e.entite_id}")})


# ---------------------------------------------------------------------------
# Tickets
# ---------------------------------------------------------------------------
def _carte_ticket(t, maintenant):
    t.chip = CHIP_PRIORITE.get(t.priorite, "neutre")
    t.initiales = initiales(t.assigne_a) if t.assigne_a else ""
    eq = next(iter(t.equipements.all()), None)
    t.ou = " · ".join(x for x in [eq.code_inventaire if eq else "", t.entite.nom if t.entite else ""] if x)
    if t.statut in (Ticket.Statut.RESOLU, Ticket.Statut.CLOTURE):
        d = timezone.localtime(t.date_resolution or t.updated_at)
        jour = "Aujourd'hui" if d.date() == timezone.localdate() else (
            "Hier" if d.date() == timezone.localdate() - timedelta(days=1) else d.strftime("%d/%m"))
        t.delai, t.delai_classe = f"{jour} {d:%H:%M}", "muted"
    elif t.date_echeance:
        reste = t.date_echeance - maintenant
        if reste.total_seconds() < 0:
            t.delai, t.delai_classe = "SLA dépassé", "t-alerte"
        else:
            h, m = divmod(int(reste.total_seconds() // 60), 60)
            j, h = divmod(h, 24)
            t.delai = "SLA " + (f"{j} j {h} h" if j else (f"{h}h {m:02d}m" if h else f"{m} min"))
            t.delai_classe = "t-alerte" if reste < timedelta(hours=2) else "muted"
    else:
        t.delai, t.delai_classe = "", "muted"
    return t


def _techniciens():
    from comptes.models import Role, Utilisateur
    return (Utilisateur.objects.filter(is_active=True).filter(
        Q(roles__role__in=[Role.TECHNICIEN, Role.ADMIN_DR, Role.SUPER_ADMIN]) | Q(is_superuser=True))
        .distinct().order_by("last_name", "first_name"))


@gestion_requise
def ticket_liste(request):
    user = request.user
    maintenant = timezone.now()
    base = _tickets(user).select_related("assigne_a", "entite").prefetch_related("equipements")
    q = request.GET.get("q", "").strip()
    if q:
        base = base.filter(Q(numero__icontains=q) | Q(titre__icontains=q) | Q(description__icontains=q))
    recents = Q(statut__in=[Ticket.Statut.RESOLU, Ticket.Statut.CLOTURE], date_resolution__gte=maintenant - timedelta(days=7))
    colonnes = [
        ("À traiter", "inbox", base.filter(statut__in=[Ticket.Statut.NOUVEAU, Ticket.Statut.ASSIGNE])),
        ("En cours", "autorenew", base.filter(statut=Ticket.Statut.EN_COURS)),
        ("En attente", "hourglass_top", base.filter(statut=Ticket.Statut.EN_ATTENTE)),
        ("Résolus récemment", "task_alt", base.filter(recents)),
    ]
    ordre_prio = {Priorite.CRITIQUE: 0, Priorite.HAUTE: 1, Priorite.NORMALE: 2, Priorite.BASSE: 3}
    vue = request.GET.get("vue", "kanban")
    cols = []
    for titre, icone, qs in colonnes:
        n = qs.count()
        if titre.startswith("Résolus"):
            items = list(qs.order_by("-date_resolution")[:15])
        else:
            items = sorted(qs.order_by("date_echeance")[:40], key=lambda t: ordre_prio.get(t.priorite, 9))[:15]
        cols.append({"titre": titre, "icone": icone, "n": n, "tickets": [_carte_ticket(t, maintenant) for t in items],
                     "reste": max(0, n - len(items))})
    resolus_30 = _tickets(user).filter(date_resolution__gte=maintenant - timedelta(days=30), date_echeance__isnull=False)
    total = resolus_30.count()
    sla = round(100 * resolus_30.filter(date_resolution__lte=F("date_echeance")).count() / total, 1) if total else None
    liste, entetes = [], []
    if vue == "liste":
        tris = OrderedDict([("numero", ("Ticket", "numero")), ("titre", ("Titre", "titre")),
                            ("priorite", ("Priorité", "priorite")), ("statut", ("Statut", "statut")),
                            ("ou", ("Équipement · entité", None)), ("assigne", ("Assigné à", "assigne_a__last_name")),
                            ("echeance", ("Échéance", "date_echeance"))])
        tri = request.GET.get("tri", "-numero")
        cle = tri.lstrip("-")
        champ = tris.get(cle, (None, None))[1] or "numero"
        ordre = ("-" if tri.startswith("-") else "") + champ
        for c, (libelle, f) in tris.items():
            sens = "" if c != cle else ("desc" if tri.startswith("-") else "asc")
            entetes.append({"libelle": libelle, "triable": bool(f), "sens": sens,
                            "url": f"?vue=liste{'&q=' + q if q else ''}&tri={'-' + c if sens == 'asc' else c}"})
        liste = [_carte_ticket(t, maintenant) for t in
                 base.filter(Q(statut__in=Ticket.STATUTS_OUVERTS) | recents).order_by(ordre, "-pk")[:300]]
    return render(request, "gestion/ticket_liste.html", {
        "colonnes": cols, "sla": sla, "vue": vue, "liste": liste, "q": q, "page": "tickets", "entetes": entetes,
        "statuts_ticket": Ticket.Statut.choices, "priorites": Priorite.choices,
        "techniciens": _techniciens(),
        "recherche_action": reverse("ticket_liste"), "recherche_placeholder": "Rechercher un ticket (numéro, titre, description)…",
        "url_ajout": admin_url("support_ticket_add")})


# ---------------------------------------------------------------------------
# Liens des e-mails vers des écrans pas encore construits : redirection vers l'administration
# ---------------------------------------------------------------------------
def vers_admin(nom_admin, avec_pk=True):
    @gestion_requise
    def vue(request, pk=None):
        return redirect(admin_url(nom_admin, pk) if avec_pk else admin_url(nom_admin))
    return vue


# ---------------------------------------------------------------------------
# Affectation rapide depuis la fiche équipement
# ---------------------------------------------------------------------------
def _utilisateurs_affectables(user, e):
    """Utilisateurs actifs proposés pour l'affectation (ceux de l'entité de l'équipement en premier)."""
    from comptes.models import Utilisateur
    qs = Utilisateur.objects.filter(is_active=True).select_related("entite").only(
        "username", "first_name", "last_name", "entite__nom", "entite__chemin")
    # Seuls les utilisateurs de l'entité de l'équipement (ou de ses sous-entités) peuvent le recevoir
    qs = qs.filter(entite__chemin__startswith=e.entite.chemin)
    return sorted(qs, key=lambda u: (u.last_name or u.username).lower())[:3000]


def _historique_affectations(e):
    from operations.models import AffectationEquipement
    lignes = (AffectationEquipement.objects.filter(equipement=e)
              .select_related("affectation").prefetch_related("affectation__lignes_beneficiaires__utilisateur")
              .order_by("-affectation__date_debut", "-pk"))
    res = []
    for l in lignes:
        a = l.affectation
        benef = [str(b) for b in a.lignes_beneficiaires.all()]
        res.append({"aff": a, "beneficiaires": ", ".join(benef) or "—", "debut": a.date_debut,
                    "fin": l.date_retour_effective or (a.date_fin if not l.actif else None), "en_cours": l.actif,
                    "etat_remise": l.get_etat_remise_display(), "etat_retour": l.get_etat_retour_display()})
    return res


@gestion_requise
def equipement_affecter(request, pk):
    from django.contrib import messages
    from comptes.models import Utilisateur
    from operations.models import Nature
    from operations.services import OperationErreur, affecter_rapidement, restituer_rapidement
    e = get_object_or_404(_equipements(request.user), pk=pk)
    if request.method != "POST":
        return redirect("equipement_detail", pk=pk)
    saisie = request.POST.get("beneficiaire", "").strip()
    login = saisie.rsplit("(", 1)[-1].rstrip(")").strip() if "(" in saisie else saisie
    beneficiaire = Utilisateur.objects.filter(username__iexact=login, is_active=True).first()
    if beneficiaire is None:
        messages.error(request, f"Utilisateur « {saisie} » introuvable : choisissez-le dans la liste proposée.")
        return redirect("equipement_detail", pk=pk)
    type_ = Nature.PROVISOIRE if request.POST.get("type") == Nature.PROVISOIRE else Nature.DEFINITIVE
    from django.utils.dateparse import parse_date
    retour = parse_date(request.POST.get("date_retour", "") or "") if type_ == Nature.PROVISOIRE else None
    try:
        if request.POST.get("reaffecter") and e.affectation_active:
            restituer_rapidement(e, request.user)
            e.refresh_from_db()
        aff, msg = affecter_rapidement(e, beneficiaire, request.user, type_, retour, request.POST.get("motif", ""))
        messages.success(request, msg)
    except OperationErreur as err:
        messages.error(request, str(err))
    return redirect("equipement_detail", pk=pk)


@gestion_requise
def equipement_transferer(request, pk):
    """Assistant de transfert : date, motif, entité de destination, prochaine affectation, état, confirmation."""
    from django.contrib import messages
    from django.utils.dateparse import parse_date
    from comptes.models import Utilisateur
    from operations.services import OperationErreur, transferer_rapidement
    e = get_object_or_404(_equipements(request.user).select_related("entite", "categorie", "modele"), pk=pk)
    _annoter_statut(e)
    saisie = request.POST if request.method == "POST" else request.GET
    if request.method == "POST":
        destination = Entite.objects.filter(pk=saisie.get("destination") or 0, actif=True).first()
        benef = None
        if saisie.get("beneficiaire"):
            benef = Utilisateur.objects.filter(pk=saisie.get("beneficiaire"), is_active=True).first()
        try:
            m = transferer_rapidement(e, destination, request.user, saisie.get("motif", ""),
                                      date_prevue=parse_date(saisie.get("date") or "") or timezone.localdate(),
                                      beneficiaire=benef, etat=saisie.get("etat") or None)
            messages.success(request, f"Transfert {m.numero} vers « {destination.nom} » demandé"
                                      + (f", puis affectation à {benef} dès la réception" if benef else "")
                                      + ". Circuit : validation → expédition → réception (Mouvements & achats).")
            return redirect("equipement_detail", pk=pk)
        except OperationErreur as err:
            messages.error(request, str(err))
    # Destinations : toutes les entités actives sauf l'entité actuelle (transferts entre directions possibles)
    entites = list(Entite.objects.filter(actif=True).exclude(pk=e.entite_id).order_by("chemin"))
    base = min((x.chemin.count("/") for x in entites), default=0)
    for x in entites:
        niveau = x.chemin.count("/") - base
        x.libelle_arbre = NBSP * 3 * niveau + ("└ " if niveau else "") + x.nom
    utilisateurs = [{"id": u.pk, "nom": u.get_full_name() or u.username, "login": u.username,
                     "chemin": u.entite.chemin, "entite": u.entite.nom}
                    for u in Utilisateur.objects.filter(is_active=True, entite__isnull=False).select_related("entite")
                    .order_by("last_name", "first_name")[:5000]]
    return render(request, "gestion/transfert_assistant.html", {
        "e": e, "entites": entites, "utilisateurs": utilisateurs,
        "chemins": {str(x.pk): x.chemin for x in entites}, "etats": Equipement.Etat.choices,
        "aujourd_hui": timezone.localdate(), "saisie": saisie, "page": "equipements"})


@gestion_requise
@require_POST
def equipement_actualiser(request, pk):
    """Demande à l'agent du poste un inventaire complet (processeur, mémoire, stockage, logiciels) tout de suite."""
    from postes.services import demander_actualisation
    e = get_object_or_404(_equipements(request.user), pk=pk)
    agent = getattr(e, "agent", None) if hasattr(e, "agent") else None
    if not agent or agent.statut != "ACTIF" or not peut_acceder_poste(request.user):
        messages.error(request, "Aucun poste supervisé actif n'est lié à cet équipement.")
    else:
        demander_actualisation(agent, request.user)
        messages.success(request, "Actualisation demandée : la fiche se mettra à jour dès que le poste aura "
                                  "envoyé son inventaire (au plus quelques minutes, poste allumé).")
    return redirect("equipement_detail", pk=e.pk)


@gestion_requise
def equipement_actualisation_etat(request, pk):
    """Suivi de l'actualisation (interrogé par la fiche toutes les 10 s)."""
    from django.http import JsonResponse
    from postes.models import Tache
    e = get_object_or_404(_equipements(request.user), pk=pk)
    agent = getattr(e, "agent", None) if hasattr(e, "agent") else None
    if not agent:
        return JsonResponse({"en_cours": False})
    t = agent.taches.filter(type=Tache.Type.INVENTAIRE).order_by("-date_creation").first()
    return JsonResponse({"en_cours": bool(t and t.statut in Tache.STATUTS_OUVERTS),
                         "statut": t.get_statut_display() if t else "",
                         "date_inventaire": agent.date_inventaire.isoformat() if agent.date_inventaire else None})


@gestion_requise
@require_POST
def equipement_changements_vus(request, pk):
    from postes.models import ChangementConfiguration
    e = get_object_or_404(_equipements(request.user), pk=pk)
    n = ChangementConfiguration.objects.filter(equipement=e, vu_le__isnull=True).update(
        vu_le=timezone.now(), vu_par=request.user)
    messages.success(request, f"{n} changement(s) de configuration marqué(s) comme vu(s).")
    return redirect("equipement_detail", pk=e.pk)


@gestion_requise
def equipement_restituer(request, pk):
    from django.contrib import messages
    from operations.services import OperationErreur, restituer_rapidement
    e = get_object_or_404(_equipements(request.user), pk=pk)
    if request.method == "POST":
        try:
            aff, doc = restituer_rapidement(e, request.user, request.POST.get("etat") or None,
                                            request.POST.get("reserves", ""))
            messages.success(request, f"{e.code_inventaire} restitué ({aff.numero}, PV {doc.numero}).")
        except OperationErreur as err:
            messages.error(request, str(err))
    return redirect("equipement_detail", pk=pk)


# ---------------------------------------------------------------------------
# Actions par lot sur l'inventaire (sélection multiple)
# ---------------------------------------------------------------------------
@gestion_requise
def equipement_lot(request):
    from collections import defaultdict
    from django.contrib import messages
    from comptes.models import Utilisateur
    from operations.models import Nature
    from operations.services import (OperationErreur, affecter_rapidement, changer_statut_equipement,
                                     historiser, restituer_rapidement)
    retour = reverse("equipement_liste") + (f"?{request.POST.get('retour')}" if request.POST.get("retour") else "")
    if request.method != "POST":
        return redirect(retour)
    ids = [int(i) for i in request.POST.getlist("ids") if i.isdigit()]
    equipements = list(_equipements(request.user).filter(pk__in=ids).select_related("entite", "categorie"))
    action, valeur = request.POST.get("action_lot", ""), request.POST.get("valeur_" + request.POST.get("action_lot", ""), "")
    if not equipements:
        messages.error(request, "Sélectionnez au moins un équipement.")
        return redirect(retour)
    if action == "export":
        return _export_csv(_equipements(request.user).filter(pk__in=[e.pk for e in equipements])
                           .select_related("categorie", "modele__marque", "entite", "localisation")
                           .order_by("code_inventaire"))
    faits, ignores = 0, []
    try:
        if action == "statut" and valeur in (S.EN_STOCK, S.EN_REPARATION, S.EN_PANNE):
            for e in equipements:
                if e.affectation_active or e.statut in Equipement.STATUTS_BLOQUANTS:
                    ignores.append(e.code_inventaire)
                    continue
                changer_statut_equipement(e, valeur, request.user, "Modification par lot")
                faits += 1
        elif action == "etat" and valeur in Equipement.Etat.values:
            for e in equipements:
                avant = e.etat
                e.etat = valeur
                e.save()
                historiser(e, HistoriqueEquipement.Type.MODIFICATION, f"État : {avant} → {valeur} (par lot)",
                           user=request.user)
                faits += 1
        elif action == "entite" and valeur.isdigit():
            from core.permissions import entites_perimetre
            cible = entites_perimetre(request.user).filter(pk=int(valeur)).first()
            if cible is None:
                raise OperationErreur("Entité hors de votre périmètre.")
            for e in equipements:
                if e.affectation_active or e.mouvement_en_cours:
                    ignores.append(e.code_inventaire)
                    continue
                avant = e.entite
                e.entite = cible
                if e.localisation_id and e.localisation.entite_id != cible.pk:
                    e.localisation = None
                e.save()
                historiser(e, HistoriqueEquipement.Type.MODIFICATION, f"Entité : {avant.nom} → {cible.nom} (par lot)",
                           user=request.user)
                faits += 1
        elif action == "affecter":
            login = valeur.rsplit("(", 1)[-1].rstrip(")").strip() if "(" in valeur else valeur.strip()
            beneficiaire = Utilisateur.objects.filter(username__iexact=login, is_active=True).first()
            if beneficiaire is None:
                raise OperationErreur(f"Utilisateur « {valeur} » introuvable : choisissez-le dans la liste.")
            par_entite = defaultdict(list)
            for e in equipements:
                if e.affectation_active:
                    ignores.append(e.code_inventaire)
                else:
                    par_entite[e.entite_id].append(e)
            for groupe in par_entite.values():  # une affectation (et une décharge) par entité
                _, msg = affecter_rapidement(groupe, beneficiaire, request.user, Nature.DEFINITIVE)
                messages.success(request, msg)
                faits += len(groupe)
        elif action == "restituer":
            for e in equipements:
                try:
                    restituer_rapidement(e, request.user)
                    faits += 1
                except OperationErreur:
                    ignores.append(e.code_inventaire)
        else:
            messages.error(request, "Choisissez une action et sa valeur.")
            return redirect(retour)
    except OperationErreur as err:
        messages.error(request, str(err))
        return redirect(retour)
    if action != "affecter":
        messages.success(request, f"Action appliquée à {faits} équipement(s).")
    if ignores:
        messages.warning(request, f"{len(ignores)} équipement(s) ignoré(s) (affecté, en transit ou non concerné) : "
                                  f"{', '.join(ignores[:20])}{'…' if len(ignores) > 20 else ''}.")
    return redirect(retour)


@gestion_requise
def ticket_lot(request):
    """Actions par lot sur les tickets sélectionnés (vue Liste) : assigner, statut, priorité."""
    from django.contrib import messages
    from comptes.models import Utilisateur
    from support import services as sv
    retour = reverse("ticket_liste") + "?" + (request.POST.get("retour") or "vue=liste")
    if request.method != "POST":
        return redirect(retour)
    ids = [int(i) for i in request.POST.getlist("ids") if i.isdigit()]
    tickets = list(_tickets(request.user).filter(pk__in=ids))
    action = request.POST.get("action_lot", "")
    valeur = request.POST.get("valeur_" + action, "")
    if not tickets:
        messages.error(request, "Sélectionnez au moins un ticket.")
        return redirect(retour)
    if action == "assigner":
        login = valeur.rsplit("(", 1)[-1].rstrip(")").strip() if "(" in valeur else valeur.strip()
        tech = Utilisateur.objects.filter(username__iexact=login, is_active=True).first()
        if tech is None:
            messages.error(request, f"Technicien « {valeur} » introuvable.")
            return redirect(retour)
        for t in tickets:
            sv.assigner(t, tech, request.user)
    elif action == "statut" and valeur in Ticket.Statut.values:
        for t in tickets:
            sv.changer_statut(t, valeur, request.user)
    elif action == "priorite" and valeur in Priorite.values:
        for t in tickets:
            sv.modifier(t, request.user, priorite=valeur)
    else:
        messages.error(request, "Choisissez une action et sa valeur.")
        return redirect(retour)
    messages.success(request, f"Action appliquée à {len(tickets)} ticket(s).")
    return redirect(retour)
