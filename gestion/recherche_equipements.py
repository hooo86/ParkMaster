"""Recherche et filtres de l'inventaire des équipements, sur tous les champs.

Recherche libre (?q=) : chaque mot (ou « expression entre guillemets ») doit se trouver dans au moins un champ —
code, n° de série, nom d'hôte, IP, MAC, catégorie, marque, modèle, entité, emplacement, fournisseur, observations,
caractéristiques (processeur, mémoire, utilisateur GLPI…), statut, état, bénéficiaire actuel, équipement de
rattachement, poste supervisé (nom, utilisateur connecté).

Filtres avancés : un critère par champ (texte « contient », liste, intervalle de dates ou de valeurs).
"""
import shlex
from datetime import timedelta

from django.db.models import Exists, OuterRef, Q, TextField
from django.db.models.functions import Cast
from django.utils.dateparse import parse_date

from inventaire.models import Equipement


def _sans_accents(t):
    import unicodedata
    return "".join(c for c in unicodedata.normalize("NFD", t or "") if unicodedata.category(c) != "Mn").lower()


def _mots(q):
    try:
        mots = shlex.split(q)
    except ValueError:  # guillemet non fermé
        mots = q.split()
    return [m for m in (x.strip() for x in mots) if m][:8]


def _beneficiaire(valeur):
    from operations.models import AffectationEquipement
    ligne = AffectationEquipement.objects.filter(equipement=OuterRef("pk"), actif=True).filter(
        Q(affectation__lignes_beneficiaires__nom__icontains=valeur)
        | Q(affectation__lignes_beneficiaires__utilisateur__username__icontains=valeur)
        | Q(affectation__lignes_beneficiaires__utilisateur__first_name__icontains=valeur)
        | Q(affectation__lignes_beneficiaires__utilisateur__last_name__icontains=valeur))
    return Exists(ligne)


def _choix(choices, mot):
    """Valeurs d'une liste de choix dont le libellé contient le mot (« panne » → EN_PANNE)."""
    m = _sans_accents(mot)
    return [v for v, l in choices if m in _sans_accents(l) or m == v.lower()]


def rechercher(qs, q):
    """Recherche libre sur tous les champs (tous les mots doivent être trouvés)."""
    mots = _mots(q)
    if not mots:
        return qs
    qs = qs.annotate(_carac_txt=Cast("caracteristiques", TextField()))
    for mot in mots:
        filtre = (Q(code_inventaire__icontains=mot) | Q(numero_serie__icontains=mot) | Q(hostname__icontains=mot) | Q(nom_netbios__icontains=mot)
                  | Q(adresse_ip__icontains=mot) | Q(adresse_mac__icontains=mot)
                  | Q(categorie__libelle__icontains=mot) | Q(modele__reference__icontains=mot)
                  | Q(modele__marque__nom__icontains=mot) | Q(entite__nom__icontains=mot)
                  | Q(entite__code__icontains=mot) | Q(localisation__libelle__icontains=mot)
                  | Q(localisation__batiment__icontains=mot) | Q(localisation__bureau__icontains=mot)
                  | Q(fournisseur__nom__icontains=mot) | Q(observations__icontains=mot)
                  | Q(_carac_txt__icontains=mot) | Q(parent__code_inventaire__icontains=mot)
                  | Q(agent__hostname__icontains=mot) | Q(agent__utilisateur_connecte__icontains=mot)
                  | _beneficiaire(mot))
        statuts = _choix(Equipement.Statut.choices, mot)
        if statuts:
            filtre |= Q(statut__in=statuts)
        etats = _choix(Equipement.Etat.choices, mot)
        if etats:
            filtre |= Q(etat__in=etats)
        qs = qs.filter(filtre)
    return qs


# Filtres « texte contient » : clé GET → (libellé, champs interrogés)
FILTRES_TEXTE = [
    ("serie", "N° de série", ["numero_serie"]),
    ("hostname", "Nom d'hôte / NetBIOS", ["hostname", "nom_netbios", "agent__hostname"]),
    ("ip", "Adresse IP", ["adresse_ip"]),
    ("mac", "Adresse MAC", ["adresse_mac"]),
    ("modele", "Modèle", ["modele__reference"]),
    ("cpu", "Processeur", ["caracteristiques__CPU"]),
    ("ram", "Mémoire", ["caracteristiques__RAM"]),
    ("disque", "Stockage", ["caracteristiques__Disque", "caracteristiques__Type de disque"]),
    ("os", "Système", ["caracteristiques__OS", "caracteristiques__Architecture"]),
    ("observations", "Observations", ["observations"]),
]
GARANTIES = [("expiree", "Expirée"), ("30", "Expire sous 30 jours"), ("90", "Expire sous 90 jours"),
             ("valide", "En cours"), ("aucune", "Non renseignée")]
SUPERVISION = [("oui", "Supervisé (agent installé)"), ("en_ligne", "Agent en ligne"), ("non", "Non supervisé")]


def filtres_avances(qs, g, aujourd_hui):
    """Applique les filtres avancés présents dans la requête ; renvoie (qs, nombre de filtres actifs)."""
    from django.conf import settings
    from django.utils import timezone
    n = 0
    for cle, _, champs in FILTRES_TEXTE:
        v = (g.get(cle) or "").strip()
        if v:
            filtre = Q()
            for c in champs:
                filtre |= Q(**{f"{c}__icontains": v})
            qs = qs.filter(filtre)
            n += 1
    if (g.get("beneficiaire") or "").strip():
        qs = qs.filter(_beneficiaire(g["beneficiaire"].strip()))
        n += 1
    for cle, champ in (("etat", "etat"), ("marque", "modele__marque_id"), ("localisation", "localisation_id"),
                       ("fournisseur", "fournisseur_id")):
        v = g.get(cle)
        if v:
            qs = qs.filter(**{champ: v})
            n += 1
    gar = g.get("garantie_etat")
    if gar:
        n += 1
        if gar == "expiree":
            qs = qs.filter(fin_garantie__lt=aujourd_hui)
        elif gar in ("30", "90"):
            qs = qs.filter(fin_garantie__range=(aujourd_hui, aujourd_hui + timedelta(days=int(gar))))
        elif gar == "valide":
            qs = qs.filter(fin_garantie__gte=aujourd_hui)
        elif gar == "aucune":
            qs = qs.filter(fin_garantie__isnull=True)
    sup = g.get("supervision")
    if sup:
        n += 1
        if sup == "non":
            qs = qs.filter(agent__isnull=True)
        elif sup == "oui":
            qs = qs.filter(agent__isnull=False)
        elif sup == "en_ligne":
            limite = timezone.now() - timedelta(minutes=settings.POSTES_INTERVALLE_MINUTES * 3)
            qs = qs.filter(agent__dernier_contact__gte=limite)
    for cle, lookup in (("acquis_du", "date_acquisition__gte"), ("acquis_au", "date_acquisition__lte")):
        d = parse_date(g.get(cle) or "")
        if d:
            qs = qs.filter(**{lookup: d})
            n += 1
    for cle, lookup in (("valeur_min", "valeur_acquisition__gte"), ("valeur_max", "valeur_acquisition__lte")):
        v = (g.get(cle) or "").replace(" ", "").replace(",", ".")
        try:
            qs = qs.filter(**{lookup: float(v)}) if v else qs
            n += bool(v)
        except ValueError:
            pass
    return qs, n


CLES_AVANCEES = ([c for c, _, _ in FILTRES_TEXTE]
                 + ["beneficiaire", "etat", "marque", "localisation", "fournisseur", "garantie_etat", "supervision",
                    "acquis_du", "acquis_au", "valeur_min", "valeur_max"])
