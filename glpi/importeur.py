"""Import GLPI → ParcMaster.

Ordre : entités, lieux, fabricants, fournisseurs, utilisateurs, matériel (+ garanties et affectations), licences.
Chaque objet importé est mémorisé (LienGlpi) : relancer l'import met à jour au lieu de dupliquer.
Les changements faits ensuite dans ParcMaster sur le statut et les affectations ne sont pas écrasés.
"""
import calendar
import difflib
import unicodedata
import re
from datetime import date

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone
from django.utils.dateparse import parse_date

from comptes.models import Utilisateur
from core.models import Entite, Localisation, Parametre
from inventaire.models import (CategorieEquipement, Equipement, Famille, Fournisseur, HistoriqueEquipement, Licence,
                               Logiciel, Marque, Modele)
from operations.models import Affectation, AffectationBeneficiaire, AffectationEquipement, Nature
from .client import ClientGlpi
from .models import ImportGlpi, LienGlpi

S = Equipement.Statut

# itemtype GLPI → (libellé, famille, préfixe d'inventaire, objet « modèle » GLPI, objet « type » GLPI)
MATERIELS = {
    "Computer": ("Ordinateur", Famille.POSTE, "PC", "ComputerModel", "ComputerType"),
    "Monitor": ("Écran", Famille.ECRAN, "ECR", "MonitorModel", "MonitorType"),
    "Printer": ("Imprimante", Famille.IMPRIMANTE, "IMP", "PrinterModel", "PrinterType"),
    "NetworkEquipment": ("Équipement réseau", Famille.RESEAU, "NET", "NetworkEquipmentModel", "NetworkEquipmentType"),
    "Peripheral": ("Périphérique", Famille.PERIPHERIQUE, "PER", "PeripheralModel", "PeripheralType"),
    "Phone": ("Téléphone", Famille.TELEPHONIE, "TEL", "PhoneModel", "PhoneType"),
}


def champ_id(objet_glpi):
    """« ComputerModel » → « computermodels_id » (nom du champ dans l'objet matériel)."""
    return objet_glpi.lower() + "s_id"


OPTIONS_PAR_DEFAUT = {"organisation": True, "utilisateurs": True, "licences": True,
                      "materiels": list(MATERIELS), "affectations": True}


SEP = chr(10)  # séparateur des lignes du journal


class Arret(Exception):
    """Interrompt une simulation pour annuler toutes les écritures."""


def ajouter_mois(d, mois):
    m = d.month - 1 + mois
    annee, m = d.year + m // 12, m % 12 + 1
    return date(annee, m, min(d.day, calendar.monthrange(annee, m)[1]))


def statut_depuis_etat(nom_etat, a_utilisateur):
    n = (nom_etat or "").lower()
    regles = [(r"r[ée]form|rebut|d[ée]class|recycl|hors parc", S.REFORME), (r"panne|\bhs\b|hors service|cass", S.EN_PANNE),
              (r"r[ée]par|maint|sav", S.EN_REPARATION), (r"pr[êe]t", S.PRETE), (r"transit|exp[ée]di", S.EN_TRANSIT),
              (r"stock|r[ée]serve|disponible", S.EN_STOCK), (r"service|production|utilis|affect|actif", S.AFFECTE)]
    for motif, statut in regles:
        if re.search(motif, n):
            return statut
    return S.AFFECTE if a_utilisateur else S.EN_STOCK


def code_valide(code):
    """Un n° d'inventaire GLPI n'est repris que s'il ressemble à un code (lettres/chiffres, sans remplissage)."""
    if not code or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9/_.-]*", code):
        return False
    return len(re.sub(r"[^A-Za-z0-9]", "", code)) >= 3


def etat_physique(nom_etat):
    """États GLPI décrivant l'état physique (Neuf, Bon état, Moyen, Mauvais…) → champ « état » ParcMaster."""
    n = _norm(nom_etat)
    for motif, etat in [(r"neuf", Equipement.Etat.NEUF), (r"bon|tres bien|excellent", Equipement.Etat.BON),
                        (r"moyen|usag|correct|passable", Equipement.Etat.USAGE),
                        (r"mauvais|panne|hs|hors service|cass|defectu", Equipement.Etat.HS)]:
        if re.search(motif, n):
            return etat
    return None


SYNONYMES_TYPES = {"desktop": "ordinateur de bureau", "pc": "ordinateur de bureau", "pc de bureau": "ordinateur de bureau",
                   "laptop": "ordinateur portable", "portable": "ordinateur portable", "notebook": "ordinateur portable",
                   "all in one": "tout en un", "monitor": "ecran", "screen": "ecran", "printer": "imprimante",
                   "switch": "commutateur", "telephone fix": "telephone fixe", "telephone": "telephone fixe"}
LIBELLES_TYPES = {"ordinateur de bureau": "Ordinateur de bureau", "ordinateur portable": "Ordinateur portable",
                  "tout en un": "Tout-en-un", "ecran": "Écran", "imprimante": "Imprimante", "commutateur": "Commutateur",
                  "telephone fixe": "Téléphone fixe"}

from core.texte import cle_lieu, norm as _norm  # noqa: E402


class Rapprochement:
    """Associe une entité GLPI à une entité ParcMaster existante : nom identique, sigle de DR (DRC, DRSE…),
    ou orthographe proche dans la même direction régionale."""

    def __init__(self, correspondances=None):
        self.entites = list(Entite.objects.all())
        # Correspondances imposées : {nom GLPI: code ParcMaster}
        par_code = {e.code.upper(): e for e in self.entites}
        self.imposees = {cle_lieu(nom): par_code.get(str(code).strip().upper())
                         for nom, code in (correspondances or {}).items()}
        self.par_cle = {}
        for e in self.entites:
            self.par_cle.setdefault(cle_lieu(e.nom), []).append(e)
        self.sigles = {}
        for e in self.entites:
            if e.type == Entite.Type.DR:
                mots = [m for m in _norm(e.nom).split() if m not in ("direction", "regionale")]
                self.sigles["dr" + "".join(m[0] for m in mots)] = e

    def trouver(self, nom, parent):
        cle = cle_lieu(nom)
        if not cle:
            return None, ""
        if self.imposees.get(cle):
            return self.imposees[cle], "correspondance manuelle"
        if len(self.par_cle.get(cle, [])) == 1:
            return self.par_cle[cle][0], "même nom"
        sigle = _norm(nom).replace(" ", "")
        if sigle in self.sigles:
            return self.sigles[sigle], "sigle"
        # Orthographe proche, parmi les entités de la même direction régionale
        dr = next((a for a in [parent] + list(parent.ancetres()) if a.type == Entite.Type.DR), None) if parent else None
        candidats = [e for e in self.entites if dr and e.chemin.startswith(dr.chemin)] or self.entites
        meilleur, score = None, 0
        for e in candidats:
            s = difflib.SequenceMatcher(None, cle, cle_lieu(e.nom)).ratio()
            if s > score:
                meilleur, score = e, s
        if meilleur and score >= (0.6 if dr else 0.85):
            return meilleur, f"nom proche, {int(score * 100)} %"
        return None, ""


class Importeur:
    def __init__(self, client, options=None, journal=None, utilisateur=None):
        self.c = client
        self.o = {**OPTIONS_PAR_DEFAUT, **(options or {})}
        self.log = journal or (lambda m: None)
        self.user = utilisateur
        self.compteurs = {}
        self.cache = {}

    # --- outils ------------------------------------------------------------
    def compter(self, cle, action):
        d = self.compteurs.setdefault(cle, {"créés": 0, "mis à jour": 0, "ignorés": 0})
        d[action] += 1

    def lien(self, itemtype, glpi_id):
        cle = (itemtype, int(glpi_id))
        if cle not in self.cache:
            l = LienGlpi.objects.filter(itemtype=itemtype, glpi_id=int(glpi_id)).first()
            self.cache[cle] = l.objet if l else None
        return self.cache[cle]

    def lier(self, itemtype, glpi_id, objet):
        LienGlpi.objects.update_or_create(itemtype=itemtype, glpi_id=int(glpi_id), defaults={
            "content_type": ContentType.objects.get_for_model(objet), "object_id": objet.pk})
        self.cache[(itemtype, int(glpi_id))] = objet

    def liste(self, itemtype):
        self.log(f"Lecture des objets {itemtype}…")
        items = list(self.c.lister(itemtype))
        self.log(f"  {len(items)} objet(s) {itemtype}")
        return items

    def dico(self, itemtype):
        """{id: objet} pour les listes de référence (types, modèles, états…)."""
        try:
            return {i["id"]: i for i in self.c.lister(itemtype)}
        except Exception as e:  # noqa: BLE001 – type absent selon la version de GLPI : on continue
            self.log(f"  (lecture de {itemtype} impossible : {e})")
            return {}

    # --- étapes --------------------------------------------------------------
    def configurations(self):
        """{id ordinateur GLPI: {CPU, RAM, Disque, Type de disque, OS, Architecture, Carte graphique}} d'après les
        composants GLPI (processeurs, barrettes mémoire, disques, système d'exploitation)."""
        if "configs" in self.cache:
            return self.cache["configs"]
        from inventaire.configuration import taille_lisible
        configs = {}

        def item(it):
            return configs.setdefault(it.get("items_id"), {})

        def ordinateur(it):
            return it.get("itemtype") == "Computer"

        procs = self.dico("DeviceProcessor")
        for it in filter(ordinateur, self.dico("Item_DeviceProcessor").values()):
            nom = (procs.get(it.get("deviceprocessors_id"), {}).get("designation") or "").strip()
            if nom:
                coeurs = int(it.get("nbcores") or 0)
                c = item(it)
                c.setdefault("_cpu", []).append(nom + (f" ({coeurs} cœurs)" if coeurs > 1 else ""))
        for it in filter(ordinateur, self.dico("Item_DeviceMemory").values()):
            c = item(it)
            c["_ram"] = c.get("_ram", 0) + float(it.get("size") or 0)
        disques = self.dico("DeviceHardDrive")
        for it in filter(ordinateur, self.dico("Item_DeviceHardDrive").values()):
            taille = taille_lisible(it.get("capacity"))
            if taille:
                c = item(it)
                c.setdefault("_disques", []).append(taille)
                nom = _norm(disques.get(it.get("deviceharddrives_id"), {}).get("designation"))
                if "ssd" in nom or "nvme" in nom:
                    c.setdefault("_types", set()).add("NVMe" if "nvme" in nom else "SSD")
                elif "hdd" in nom or "sata" in nom or "rpm" in nom:
                    c.setdefault("_types", set()).add("HDD")
        cartes = self.dico("DeviceGraphicCard")
        for it in filter(ordinateur, self.dico("Item_DeviceGraphicCard").values()):
            nom = (cartes.get(it.get("devicegraphiccards_id"), {}).get("designation") or "").strip()
            if nom:
                item(it).setdefault("_gpu", []).append(nom)
        systemes, versions = self.dico("OperatingSystem"), self.dico("OperatingSystemVersion")
        archis = self.dico("OperatingSystemArchitecture")
        for it in filter(ordinateur, self.dico("Item_OperatingSystem").values()):
            nom = (systemes.get(it.get("operatingsystems_id"), {}).get("name") or "").strip()
            version = (versions.get(it.get("operatingsystemversions_id"), {}).get("name") or "").strip()
            c = item(it)
            if nom:
                c["OS"] = f"{nom} {version}".strip() if version and version.lower() not in nom.lower() else nom
            archi = (archis.get(it.get("operatingsystemarchitectures_id"), {}).get("name") or "").strip()
            if archi:
                c["Architecture"] = archi
        for c in configs.values():
            if c.get("_cpu"):
                c["CPU"] = " + ".join(dict.fromkeys(c.pop("_cpu")))
            if c.get("_ram"):
                c["RAM"] = taille_lisible(c.pop("_ram"))
            if c.get("_disques"):
                c["Disque"] = " + ".join(c.pop("_disques"))
            if c.get("_types"):
                c["Type de disque"] = " + ".join(sorted(c.pop("_types")))
            if c.get("_gpu"):
                c["Carte graphique"] = " + ".join(dict.fromkeys(c.pop("_gpu")))
            for cle in [k for k in c if k.startswith("_")]:
                c.pop(cle)
        self.cache["configs"] = configs
        self.log(f"  configuration matérielle trouvée pour {len([c for c in configs.values() if c])} ordinateur(s)")
        return configs

    def configuration_seule(self):
        """Complète seulement la configuration matérielle des ordinateurs déjà importés (rien d'autre n'est modifié)."""
        self.log("Mise à jour de la configuration matérielle des ordinateurs déjà importés…")
        for glpi_id, config in self.configurations().items():
            e = self.lien("Computer", glpi_id) if glpi_id is not None else None
            if e is None or not config:
                continue
            carac = {**(e.caracteristiques or {}), **config}
            if carac != (e.caracteristiques or {}):
                e.caracteristiques = carac
                e.save(update_fields=["caracteristiques", "updated_at"])
                self.compter("configuration matérielle", "mis à jour")
            else:
                self.compter("configuration matérielle", "ignorés")
        return self.compteurs

    def executer(self):
        if self.o.get("configuration_seule"):
            return self.configuration_seule()
        debut = timezone.now()
        if self.o["organisation"]:
            self.entites()
            self.lieux()
            self.fournisseurs()
        self.marques = {i["id"]: i.get("name", "") for i in self.c.lister("Manufacturer")}
        if self.o["utilisateurs"]:
            self.utilisateurs()
        for itemtype in self.o["materiels"]:
            if itemtype in MATERIELS:
                self.materiels(itemtype)
        if self.o["licences"]:
            self.licences()
        self.log(f"Terminé en {(timezone.now() - debut).seconds} s.")
        return self.compteurs

    def entite_racine(self):
        code = self.o.get("entite_racine")
        e = Entite.objects.filter(code=code).first() if code else None
        return e or Entite.objects.filter(parent__isnull=True).order_by("pk").first()

    def entite(self, glpi_id):
        if glpi_id in (None, "", -1):
            return self.entite_racine()
        return self.lien("Entity", glpi_id) or self.entite_racine()

    def entites(self):
        items = sorted(self.liste("Entity"), key=lambda e: (e.get("level") or 0, e["id"]))
        racine = self.entite_racine()
        # Si l'arborescence existe déjà dans ParcMaster (ex. import Excel), on y rattache les entités GLPI
        # au lieu d'en créer de nouvelles.
        mode = self.o.get("entites_mode") or ("rapprocher" if Entite.objects.count() > 1 else "creer")
        rappro = Rapprochement(self.o.get("correspondances")) if mode == "rapprocher" else None
        if rappro:
            self.log("Entités : rapprochement avec l'arborescence ParcMaster existante (aucune création).")
        for it in items:
            if it["id"] == 0 or it.get("entities_id") in (None, -1, ""):
                # Entité racine GLPI : rattachée à l'entité racine ParcMaster (créée si besoin)
                if racine is None:
                    racine = Entite.objects.create(code="DG", nom=it.get("name") or "Direction Générale", type=Entite.Type.DG)
                    self.compter("entités", "créés")
                cible = racine
                if rappro:
                    # Racine GLPI « Direction Générale » : l'entité ParcMaster du même nom si elle existe
                    meme_nom = [e for e in rappro.entites if _norm(e.nom) == _norm(it.get("name"))]
                    if len(meme_nom) == 1:
                        cible = meme_nom[0]
                        self.log(f"  {it.get('name')} (racine GLPI) → {cible.nom} (même nom)")
                self.lier("Entity", it["id"], cible)
                continue
            parent = self.lien("Entity", it["entities_id"]) or racine
            if rappro:
                cible, comment = rappro.trouver(it.get("name") or "", parent)
                if cible is None:
                    cible = parent
                    self.log(f"  {it.get('completename') or it.get('name')} : aucune entité correspondante, "
                             f"matériel rattaché à « {parent.nom} »")
                    self.compter("entités", "ignorés")
                else:
                    self.log(f"  {it.get('completename') or it.get('name')} → {cible.nom} ({comment})")
                    self.compter("entités", "mis à jour")
                self.lier("Entity", it["id"], cible)
                continue
            existant = self.lien("Entity", it["id"])
            niveau = Entite.NIVEAUX.get(parent.type, 0) + 1
            type_ = Entite.Type.DR if niveau <= 1 else Entite.Type.UNITE
            nom = (it.get("name") or f"Entité {it['id']}")[:200]
            if existant:
                if (existant.nom, existant.parent_id) != (nom, parent.pk):
                    existant.nom, existant.parent = nom, parent
                    existant.save()
                    self.compter("entités", "mis à jour")
                continue
            e = Entite.objects.filter(nom__iexact=nom, parent=parent).first()
            if e is None:
                e = Entite.objects.create(code=f"GLPI-{it['id']}", nom=nom, type=type_, parent=parent)
                self.compter("entités", "créés")
            self.lier("Entity", it["id"], e)

    def lieux(self):
        for it in self.liste("Location"):
            entite = self.entite(it.get("entities_id"))
            champs = {"entite": entite, "libelle": (it.get("completename") or it.get("name") or "")[:150],
                      "batiment": (it.get("building") or "")[:100], "bureau": (it.get("room") or "")[:50]}
            l = self.lien("Location", it["id"])
            if l:
                for k, v in champs.items():
                    setattr(l, k, v)
                l.save()
                self.compter("lieux", "mis à jour")
            else:
                self.lier("Location", it["id"], Localisation.objects.create(**champs))
                self.compter("lieux", "créés")

    def fournisseurs(self):
        for it in self.liste("Supplier"):
            nom = (it.get("name") or "").strip()[:200]
            if not nom:
                continue
            f, cree = Fournisseur.objects.get_or_create(nom=nom, defaults={
                "email": (it.get("email") or "")[:254], "telephone": (it.get("phonenumber") or "")[:50],
                "adresse": (it.get("address") or "")[:300]})
            self.lier("Supplier", it["id"], f)
            self.compter("fournisseurs", "créés" if cree else "ignorés")

    def utilisateurs(self):
        emails = {}
        for e in self.dico("UserEmail").values():
            if e.get("is_default") or e.get("users_id") not in emails:
                emails[e.get("users_id")] = e.get("email") or ""
        source = Utilisateur.Source.AD if Parametre.get("AD_ENABLED") else Utilisateur.Source.LOCAL
        for it in self.liste("User"):
            login = (it.get("name") or "").strip()[:150]
            if not login or login.lower() in ("glpi", "glpi-system", "post-only", "tech", "normal"):
                self.compter("utilisateurs", "ignorés")
                continue
            u = self.lien("User", it["id"]) or Utilisateur.objects.filter(username__iexact=login).first()
            champs = {"first_name": (it.get("firstname") or "")[:150], "last_name": (it.get("realname") or "")[:150],
                      "email": (emails.get(it["id"]) or "")[:254], "telephone": (it.get("phone") or "")[:50]}
            if u is None:
                u = Utilisateur(username=login, source=source, is_active=bool(it.get("is_active", 1)),
                                entite=self.entite(it.get("entities_id")), **champs)
                u.set_unusable_password()
                u.save()
                self.compter("utilisateurs", "créés")
            else:
                modifie = False
                for k, v in champs.items():
                    if v and not getattr(u, k):  # on complète sans écraser ce que l'AD a renseigné
                        setattr(u, k, v)
                        modifie = True
                if modifie:
                    u.save()
                self.compter("utilisateurs", "mis à jour" if modifie else "ignorés")
            self.lier("User", it["id"], u)

    def categorie(self, itemtype, type_glpi):
        libelle_defaut, famille, prefixe = MATERIELS[itemtype][:3]
        nom = ((type_glpi or {}).get("name") or "").strip() or libelle_defaut
        if itemtype in ("Computer", "NetworkEquipment") and re.search(r"serv", nom, re.I):
            famille, prefixe = Famille.SERVEUR, "SRV"
        if itemtype == "Printer" and "imprim" not in _norm(nom):
            nom = f"Imprimante {nom[:1].lower()}{nom[1:]}"  # « Laser » → « Imprimante laser »
        # Types GLPI équivalents regroupés (casse, accents, anglais/français)
        cle = SYNONYMES_TYPES.get(_norm(nom), _norm(nom))
        nom = LIBELLES_TYPES.get(cle, nom)
        code = f"GLPI-{itemtype[:10].upper()}-{(type_glpi or {}).get('id', 0)}"[:30]
        cat = CategorieEquipement.objects.filter(code=code).first()
        if cat is None:
            cat = next((c for c in CategorieEquipement.objects.filter(famille=famille)
                        if SYNONYMES_TYPES.get(_norm(c.libelle), _norm(c.libelle)) == cle), None)
        if cat is None:
            cat = CategorieEquipement.objects.create(code=code, libelle=nom[:100], famille=famille, prefixe_inventaire=prefixe)
            self.compter("catégories", "créés")
        return cat

    def modele(self, categorie, marque_nom, modele_glpi):
        if not modele_glpi or not modele_glpi.get("name"):
            return None
        marque, _ = Marque.objects.get_or_create(nom=(marque_nom or "Inconnu").strip()[:100] or "Inconnu")
        m, cree = Modele.objects.get_or_create(marque=marque, reference=modele_glpi["name"][:150],
                                               defaults={"categorie": categorie})
        if cree:
            self.compter("modèles", "créés")
        return m

    def materiels(self, itemtype):
        libelle, _, _, objet_modele, objet_type = MATERIELS[itemtype]
        champ_modele, champ_type = champ_id(objet_modele), champ_id(objet_type)
        modeles, types = self.dico(objet_modele), self.dico(objet_type)
        if "etats" not in self.cache:
            self.cache["etats"] = self.dico("State")
        etats = self.cache["etats"]
        infocoms = self.cache.get("infocoms")
        if infocoms is None:
            infocoms = {(i.get("itemtype"), i.get("items_id")): i for i in self.dico("Infocom").values()}
            self.cache["infocoms"] = infocoms
        cle = f"matériel ({libelle.lower()})"
        for it in self.liste(itemtype):
            info = infocoms.get((itemtype, it["id"]), {})
            categorie = self.categorie(itemtype, types.get(it.get(champ_type)))
            modele = self.modele(categorie, self.marques.get(it.get("manufacturers_id")), modeles.get(it.get(champ_modele)))
            achat = parse_date(str(info.get("buy_date") or "")) if info.get("buy_date") else None
            debut_garantie = parse_date(str(info.get("warranty_date") or "")) if info.get("warranty_date") else achat
            fin_garantie = (ajouter_mois(debut_garantie, int(info["warranty_duration"]))
                            if debut_garantie and int(info.get("warranty_duration") or 0) > 0 else None)
            champs = {
                "categorie": categorie, "modele": modele, "numero_serie": (it.get("serial") or "")[:100],
                "entite": self.entite(it.get("entities_id")),
                "localisation": self.lien("Location", it["locations_id"]) if it.get("locations_id") else None,
                "observations": (it.get("comment") or "")[:5000],
                "date_acquisition": achat, "fin_garantie": fin_garantie,
                "valeur_acquisition": info.get("value") or None,
                "fournisseur": self.lien("Supplier", info["suppliers_id"]) if info.get("suppliers_id") else None,
            }
            # Informations GLPI sans équivalent direct, conservées sur la fiche
            infos = {"N° inventaire GLPI": (it.get("otherserial") or "").strip(),
                     "Utilisateur (GLPI)": (it.get("contact") or "").strip(),
                     "Poste téléphonique (GLPI)": (it.get("contact_num") or "").strip()}
            if itemtype not in ("Computer", "NetworkEquipment"):
                infos["Nom GLPI"] = (it.get("name") or "").strip()
            else:
                champs["hostname"] = (it.get("name") or "")[:100]
            if itemtype == "Computer":
                infos.update(self.configurations().get(it["id"], {}))
            champs["caracteristiques"] = {k: v for k, v in infos.items() if v}
            etat = etats.get(it.get("states_id"), {})
            nom_etat = etat.get("completename") or etat.get("name") or ""
            if etat_physique(nom_etat):
                champs["etat"] = etat_physique(nom_etat)
            if re.search(r"introuvable|perdu|vol", _norm(nom_etat)):
                champs["observations"] = f"[GLPI : {nom_etat}] " + champs["observations"]
            e = self.lien(itemtype, it["id"])
            if e is not None:
                for k, v in champs.items():
                    if k == "caracteristiques":
                        v = {**(e.caracteristiques or {}), **v}
                    setattr(e, k, v)
                e.save()
                self.compter(cle, "mis à jour")
                continue
            beneficiaire = self.lien("User", it["users_id"]) if it.get("users_id") else None
            utilise = bool(beneficiaire or infos["Utilisateur (GLPI)"])
            e = Equipement(statut=statut_depuis_etat(nom_etat, utilise), **champs)
            code = (it.get("otherserial") or "").strip()[:40]
            if not code_valide(code):
                code = ""  # « - », « // », « ....min209 » : un code ParcMaster est attribué
            if code and not Equipement.objects.filter(code_inventaire=code).exists():
                e.code_inventaire = code
            e.save()
            self.lier(itemtype, it["id"], e)
            HistoriqueEquipement.objects.create(equipement=e, type_evenement=HistoriqueEquipement.Type.CREATION,
                                                description=f"Importé depuis GLPI ({itemtype} n° {it['id']})",
                                                utilisateur=self.user)
            self.compter(cle, "créés")
            if self.o["affectations"] and beneficiaire and e.statut in (S.AFFECTE, S.PRETE):
                self.affecter(e, beneficiaire)

    def affecter(self, equipement, utilisateur):
        a = Affectation.objects.create(type=Nature.DEFINITIVE, entite=equipement.entite, statut=Affectation.Statut.ACTIVE,
                                       motif="Reprise de l'affectation GLPI", demandeur=self.user)
        AffectationBeneficiaire.objects.create(affectation=a, utilisateur=utilisateur, principal=True)
        AffectationEquipement.objects.create(affectation=a, equipement=equipement, actif=True)
        HistoriqueEquipement.objects.create(equipement=equipement, type_evenement=HistoriqueEquipement.Type.AFFECTATION,
                                            description=f"Affecté à {utilisateur} (repris de GLPI)", utilisateur=self.user)
        self.compter("affectations", "créés")

    def licences(self):
        logiciels = self.dico("Software")
        for it in self.liste("SoftwareLicense"):
            sw = logiciels.get(it.get("softwares_id"), {})
            nom_logiciel = (sw.get("name") or it.get("name") or "Logiciel").strip()[:150]
            logiciel, _ = Logiciel.objects.get_or_create(nom=nom_logiciel,
                                                         editeur=(self.marques.get(sw.get("manufacturers_id")) or "")[:150])
            nombre = int(it.get("number") or 1)
            champs = {"logiciel": logiciel, "libelle": (it.get("name") or "")[:200], "cle": it.get("serial") or "",
                      "nb_postes": 9999 if nombre < 0 else max(nombre, 1),
                      "date_expiration": parse_date(str(it.get("expire") or "")) if it.get("expire") else None,
                      "entite": self.entite(it.get("entities_id")), "observations": (it.get("comment") or "")[:5000]}
            l = self.lien("SoftwareLicense", it["id"])
            if l:
                for k, v in champs.items():
                    setattr(l, k, v)
                l.save()
                self.compter("licences", "mis à jour")
            else:
                self.lier("SoftwareLicense", it["id"], Licence.objects.create(**champs))
                self.compter("licences", "créés")


def client_configure():
    """Source configurée : sauvegarde SQL, base MySQL de GLPI (par défaut) ou API REST."""
    source = Parametre.get("GLPI_SOURCE") or "mysql"
    if source == "dump":
        from .client_dump import ClientGlpiDump
        return ClientGlpiDump(Parametre.get("GLPI_DUMP_CHEMIN"))
    if source == "mysql":
        from .client_sql import ClientGlpiSql
        return ClientGlpiSql(Parametre.get("GLPI_DB_HOTE"), Parametre.get("GLPI_DB_BASE"),
                             Parametre.get("GLPI_DB_UTILISATEUR"), Parametre.get("GLPI_DB_MOT_DE_PASSE"),
                             port=Parametre.get("GLPI_DB_PORT"), prefixe=Parametre.get("GLPI_DB_PREFIXE"))
    return ClientGlpi(Parametre.get("GLPI_URL"), Parametre.get("GLPI_APP_TOKEN"), Parametre.get("GLPI_USER_TOKEN"),
                      verifier_ssl=Parametre.get("GLPI_VERIFIER_SSL"))


def executer_import(job, client=None):
    """Exécute un import enregistré (appelé par la commande `importer_glpi`, en tâche de fond)."""
    lignes = []

    def journal(m):
        lignes.append(f"{timezone.localtime():%H:%M:%S}  {m}")
        if not job.simulation:  # en simulation, la transaction annulée emporterait ces écritures
            ImportGlpi.objects.filter(pk=job.pk).update(journal=SEP.join(lignes[-400:]))

    ImportGlpi.objects.filter(pk=job.pk).update(statut=ImportGlpi.Statut.EN_COURS, date_debut=timezone.now())
    client = client or client_configure()
    try:
        with client:
            journal(({"ClientGlpiSql": "Connexion à la base GLPI ouverte", "ClientGlpiDump": "Sauvegarde SQL de GLPI chargée"}
                     .get(type(client).__name__, "Session GLPI ouverte")) + (" — SIMULATION : rien ne sera enregistré" if job.simulation else ""))
            imp = Importeur(client, job.options, journal, job.lance_par)
            if job.simulation:
                try:
                    with transaction.atomic():
                        imp.executer()
                        raise Arret
                except Arret:
                    journal("Simulation terminée : toutes les écritures ont été annulées.")
            else:
                imp.executer()  # objet par objet : un import interrompu se reprend sans doublon
        ImportGlpi.objects.filter(pk=job.pk).update(statut=ImportGlpi.Statut.TERMINE, compteurs=imp.compteurs,
                                                    date_fin=timezone.now(), journal=SEP.join(lignes[-400:]))
    except Exception as e:  # noqa: BLE001 – tout échec est consigné dans le journal de l'import
        journal(f"ÉCHEC : {e}")
        ImportGlpi.objects.filter(pk=job.pk).update(statut=ImportGlpi.Statut.ECHEC, date_fin=timezone.now(),
                                                    journal=SEP.join(lignes[-400:]))
    job.refresh_from_db()
    return job
