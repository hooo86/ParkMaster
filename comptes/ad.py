"""Intégration Active Directory (LDAP / LDAPS) via ldap3 : authentification et synchronisation."""
import logging
import re
import uuid

from django.db import transaction
from django.utils import timezone

from core.models import Entite, Parametre
from .models import MappingGroupeAD, Utilisateur, UtilisateurRole

log = logging.getLogger("parcinfo.ad")

ATTRIBUTS = ["objectGUID", "sAMAccountName", "userPrincipalName", "givenName", "sn", "displayName", "mail",
             "telephoneNumber", "mobile", "title", "department", "physicalDeliveryOfficeName", "company",
             "memberOf", "userAccountControl", "distinguishedName"]
UAC_DESACTIVE = 0x2


def _serveur():
    from ldap3 import Server
    url = Parametre.get("AD_SERVER")
    if not url:
        raise RuntimeError("AD_SERVER n'est pas configuré.")
    return Server(url, use_ssl=Parametre.get("AD_USE_SSL") or url.lower().startswith("ldaps"),
                  get_info="SCHEMA", connect_timeout=10)


def _identifiant_bind(login):
    if "@" in login or "\\" in login or login.lower().startswith("cn="):
        return login
    domaine = Parametre.get("AD_DOMAIN") or ""
    if "." in domaine:
        return f"{login}@{domaine}"
    return f"{domaine}\\{login}" if domaine else login


def connexion(login=None, mot_de_passe=None):
    from ldap3 import Connection, NTLM, SIMPLE
    login = login or Parametre.get("AD_BIND_USER")
    mot_de_passe = mot_de_passe if mot_de_passe is not None else Parametre.get("AD_BIND_PASSWORD")
    ident = _identifiant_bind(login)
    auth = NTLM if ("\\" in ident and not ident.lower().startswith("cn=")) else SIMPLE
    return Connection(_serveur(), user=ident, password=mot_de_passe, authentication=auth,
                      auto_bind=True, receive_timeout=15, raise_exceptions=True)


def _val(entry, attr, defaut=""):
    try:
        v = entry[attr].value
    except Exception:
        return defaut
    if v is None:
        return defaut
    return v


def _guid(entry):
    v = _val(entry, "objectGUID", None)
    if isinstance(v, bytes):
        return str(uuid.UUID(bytes_le=v))
    return str(v).strip("{}") if v else None


def unites_organisationnelles(dn):
    """« CN=X,OU=Antenne Sétif,OU=Unité Béjaia,DC=lnhc,DC=adds » → ["Antenne Sétif", "Unité Béjaia"] (de la plus
    précise à la plus large)."""
    res = []
    for partie in re.split(r"(?<!\\),", str(dn or "")):
        cle, _, valeur = partie.strip().partition("=")
        if cle.strip().upper() == "OU" and valeur:
            res.append(valeur.replace("\\,", ",").strip())
    return res


class IndexEntites:
    """Retrouve l'entité ParcMaster qui porte le même nom qu'une OU (casse, accents et « Unité/Antenne » ignorés)."""

    def __init__(self):
        from core.texte import cle_lieu, norm
        self.norm, self.cle = norm, cle_lieu
        self.par_nom, self.par_cle = {}, {}
        for e in Entite.objects.filter(actif=True):
            self.par_nom.setdefault(norm(e.nom), []).append(e)
            self.par_cle.setdefault(cle_lieu(e.nom), []).append(e)
            self.par_nom.setdefault(norm(e.code), []).append(e)

    def trouver(self, nom):
        for index, cle in ((self.par_nom, self.norm(nom)), (self.par_cle, self.cle(nom))):
            trouvees = index.get(cle, [])
            if cle and len(trouvees) == 1:
                return trouvees[0]
        return None


def _trouver_entite(entry, index=None):
    """Entité de l'utilisateur : son OU (la plus précise qui correspond à une entité du même nom),
    à défaut l'attribut « Bureau » (physicalDeliveryOfficeName) contenant un code ou un nom d'entité."""
    index = index or IndexEntites()
    for ou in unites_organisationnelles(_val(entry, "distinguishedName")):
        e = index.trouver(ou)
        if e:
            return e
    attr = Parametre.get("AD_ATTRIBUT_ENTITE", "physicalDeliveryOfficeName") or "physicalDeliveryOfficeName"
    valeur = str(_val(entry, attr) or "").strip()
    return index.trouver(valeur) if valeur else None


@transaction.atomic
def maj_utilisateur(entry, index=None):
    """Crée ou met à jour l'utilisateur local à partir de l'entrée AD. Retourne (utilisateur, etait_actif).

    Un compte local déjà lié à ce compte AD (champ compte_ad) est mis à jour sans changer son identifiant."""
    guid = _guid(entry)
    login = str(_val(entry, "sAMAccountName")).lower()
    if not login:
        return None, False
    user = ((Utilisateur.objects.filter(ad_guid=guid).first() if guid else None)
            or Utilisateur.objects.filter(compte_ad__iexact=login).first()
            or Utilisateur.objects.filter(username__iexact=login).first())
    etait_actif = user.is_active if user else False
    if user is None:
        user = Utilisateur(username=login, source=Utilisateur.Source.AD)
        user.set_unusable_password()
    uac = int(_val(entry, "userAccountControl", 0) or 0)
    user.ad_guid = guid
    user.compte_ad = login
    # Compte local lié (ex. « admin » lié à « h.badi ») : on garde son identifiant et sa source
    lie_a_un_compte_local = bool(user.pk) and user.username.lower() != login
    user.first_name = str(_val(entry, "givenName"))[:150]
    user.last_name = str(_val(entry, "sn"))[:150] or str(_val(entry, "displayName"))[:150]
    user.email = str(_val(entry, "mail"))[:254]
    user.telephone = str(_val(entry, "telephoneNumber") or _val(entry, "mobile"))[:50]
    user.fonction = str(_val(entry, "title"))[:150]
    user.service = str(_val(entry, "department"))[:150]
    user.is_active = not (uac & UAC_DESACTIVE) or (lie_a_un_compte_local and user.is_superuser)
    if not lie_a_un_compte_local:
        user.source = Utilisateur.Source.AD
    user.derniere_synchro = timezone.now()
    entite = _trouver_entite(entry, index)
    if entite:
        user.entite = entite
    user.save()

    groupes = _val(entry, "memberOf", []) or []
    if isinstance(groupes, str):
        groupes = [groupes]
    attendus = set()
    for mapping in MappingGroupeAD.objects.all():
        if mapping.correspond(groupes):
            attendus.add((mapping.role, mapping.entite_id))
    for ur in user.roles.filter(depuis_ad=True):
        if (ur.role, ur.entite_id) not in attendus:
            ur.delete()
    for role, entite_id in attendus:
        UtilisateurRole.objects.get_or_create(utilisateur=user, role=role, entite_id=entite_id,
                                              defaults={"depuis_ad": True})
    return user, etait_actif


def verifier_mot_de_passe(compte, mot_de_passe):
    """True si le mot de passe AD du compte est correct (bind LDAP) ; lève une exception si l'AD est injoignable."""
    from ldap3.core.exceptions import LDAPBindError, LDAPInvalidCredentialsResult
    if not compte or not mot_de_passe:
        return False
    try:
        connexion(compte, mot_de_passe).unbind()
        return True
    except (LDAPBindError, LDAPInvalidCredentialsResult) as exc:
        log.info("Mot de passe AD refusé pour %s : %s", compte, exc)
        return False


def authentifier(login, mot_de_passe):
    """Vérifie le couple login / mot de passe auprès de l'AD ; retourne l'utilisateur synchronisé ou None."""
    if not mot_de_passe:
        return None
    from ldap3.core.exceptions import LDAPException
    sam = login.split("\\")[-1].split("@")[0]
    try:
        conn = connexion(login, mot_de_passe)
    except LDAPException as exc:
        log.info("Échec d'authentification AD pour %s : %s", login, exc)
        return None
    try:
        from ldap3.utils.conv import escape_filter_chars
        conn.search(Parametre.get("AD_BASE_DN"), f"(&(objectClass=user)(sAMAccountName={escape_filter_chars(sam)}))",
                    attributes=ATTRIBUTS)
        if not conn.entries:
            return None
        user, _ = maj_utilisateur(conn.entries[0])
        return user
    finally:
        conn.unbind()


def synchroniser():
    """Synchronise tous les comptes AD (recherche paginée). Retourne des statistiques."""
    from notifications.models import Evenement
    from notifications.services import destinataires_gestion, notifier
    from operations.models import Affectation
    from django.conf import settings

    stats = {"lus": 0, "crees": 0, "maj": 0, "desactives": 0, "departs_avec_materiel": 0}
    avant = set(Utilisateur.objects.values_list("pk", flat=True))
    index = IndexEntites()
    conn = connexion()
    try:
        cookie = None
        while True:
            conn.search(Parametre.get("AD_BASE_DN"), Parametre.get("AD_USER_FILTER"), attributes=ATTRIBUTS,
                        paged_size=500, paged_cookie=cookie)
            for entry in conn.entries:
                stats["lus"] += 1
                user, etait_actif = maj_utilisateur(entry, index)
                if user is None:
                    continue
                stats["crees" if user.pk not in avant else "maj"] += 1
                if etait_actif and not user.is_active:
                    stats["desactives"] += 1
                    affs = list(Affectation.objects.filter(beneficiaires=user, statut=Affectation.Statut.ACTIVE)
                                .distinct())
                    if affs:
                        stats["departs_avec_materiel"] += 1
                        notifier(Evenement.DEPART_UTILISATEUR, destinataires_gestion(user.entite),
                                 {"utilisateur": user, "affectations": affs,
                                  "lien": settings.APP_URL.rstrip("/") + affs[0].get_absolute_url()},
                                 objet=user, cle_dedup=f"depart-{user.pk}")
            cookie = (conn.result.get("controls", {}).get("1.2.840.113556.1.4.319", {})
                      .get("value", {}).get("cookie"))
            if not cookie:
                break
    finally:
        conn.unbind()
    return stats


def tester_connexion():
    conn = connexion()
    try:
        conn.search(Parametre.get("AD_BASE_DN"), "(objectClass=domain)", attributes=["name"], size_limit=1)
        return True, f"Connexion réussie à {Parametre.get('AD_SERVER')} ({conn.user})"
    finally:
        conn.unbind()


def lire_annuaire(conn):
    """Toutes les entrées utilisateurs de l'annuaire (recherche paginée)."""
    cookie, res = None, []
    while True:
        conn.search(Parametre.get("AD_BASE_DN"), Parametre.get("AD_USER_FILTER"), attributes=ATTRIBUTS,
                    paged_size=500, paged_cookie=cookie)
        res.extend(conn.entries)
        cookie = (conn.result.get("controls", {}).get("1.2.840.113556.1.4.319", {}).get("value", {}).get("cookie"))
        if not cookie:
            return res


def apercu():
    """Lecture seule de l'annuaire : comptes trouvés, rattachement OU → entité, OU sans entité correspondante."""
    index = IndexEntites()
    conn = connexion()
    try:
        entrees = lire_annuaire(conn)
    finally:
        conn.unbind()
    existants = {u.lower() for u in Utilisateur.objects.values_list("compte_ad", flat=True) if u} |         {u.lower() for u in Utilisateur.objects.values_list("username", flat=True)}
    par_entite, sans_entite, ou_inconnues = {}, 0, {}
    nouveaux = actifs = 0
    for e in entrees:
        login = str(_val(e, "sAMAccountName")).lower()
        if not login:
            continue
        actifs += 0 if int(_val(e, "userAccountControl", 0) or 0) & UAC_DESACTIVE else 1
        nouveaux += login not in existants
        entite = _trouver_entite(e, index)
        if entite:
            par_entite[entite.nom] = par_entite.get(entite.nom, 0) + 1
        else:
            sans_entite += 1
            ous = unites_organisationnelles(_val(e, "distinguishedName"))
            cle = " › ".join(reversed(ous)) or "(aucune OU)"
            ou_inconnues[cle] = ou_inconnues.get(cle, 0) + 1
    return {"total": len(entrees), "actifs": actifs, "nouveaux": nouveaux, "sans_entite": sans_entite,
            "par_entite": sorted(par_entite.items(), key=lambda x: -x[1]),
            "ou_inconnues": sorted(ou_inconnues.items(), key=lambda x: -x[1])}
