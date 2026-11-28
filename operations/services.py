"""Logique métier : validations, affectations, mouvements, réceptions, réformes.

Toutes les opérations passent par ces fonctions (vues, admin, tests) pour garantir
les contrôles, l'historique des équipements, les documents et les notifications.
"""
from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import IntegrityError, transaction
from django.utils import timezone

from comptes.models import Role
from core.models import JournalAudit
from core.permissions import peut_gerer_entite
from inventaire.models import Equipement, HistoriqueEquipement
from notifications.models import Evenement
from notifications.services import destinataires_gestion, notifier, utilisateurs_avec_role
from .documents import generer_document, ligne_equipement
from .models import (Affectation, AffectationBeneficiaire, AffectationEquipement, Document, Mouvement,
                     MouvementLigne, Nature, ReceptionAchat, Reforme, ReformeEquipement, RegleValidation,
                     Validation)

S = Equipement.Statut


class OperationErreur(Exception):
    """Erreur métier affichée à l'utilisateur."""


def lien(obj):
    return settings.APP_URL.rstrip("/") + obj.get_absolute_url()


def journaliser(user, obj, description):
    JournalAudit.objects.create(
        utilisateur=user if getattr(user, "pk", None) else None, action=JournalAudit.Action.ACTION,
        content_type=ContentType.objects.get_for_model(obj), object_id=str(obj.pk),
        objet_repr=str(obj)[:255], description=description[:500])


def historiser(equipement, type_evt, description, operation=None, user=None, avant=None, apres=None):
    HistoriqueEquipement.objects.create(
        equipement=equipement, type_evenement=type_evt, description=description[:500],
        donnees_avant=avant, donnees_apres=apres,
        content_type=ContentType.objects.get_for_model(operation) if operation is not None else None,
        object_id=operation.pk if operation is not None else None,
        utilisateur=user if getattr(user, "pk", None) else None,
    )


def changer_statut_equipement(e, statut, user=None, motif="", operation=None, type_evt=None, champs=None):
    """Change statut (et autres champs) d'un équipement avec historique ; alerte si panne."""
    avant = {"statut": e.statut, "entite": e.entite.nom, "etat": e.etat}
    e.statut = statut
    for k, v in (champs or {}).items():
        setattr(e, k, v)
    e.save()
    apres = {"statut": e.statut, "entite": e.entite.nom, "etat": e.etat}
    historiser(e, type_evt or HistoriqueEquipement.Type.STATUT,
               motif or f"Statut : {S(avant['statut']).label} → {e.get_statut_display()}",
               operation, user, avant, apres)
    if statut == S.EN_PANNE and avant["statut"] != S.EN_PANNE:
        notifier(Evenement.EQUIPEMENT_PANNE,
                 destinataires_gestion(e.entite, [Role.ADMIN_DR, Role.TECHNICIEN]),
                 {"equipement": e, "motif": motif, "lien": lien(e)}, objet=e)


LIBELLES_OPERATION = {Affectation: "Affectation", Mouvement: "Mouvement de matériel", Reforme: "Réforme"}


# ---------------------------------------------------------------------------
# Circuit de validation
# ---------------------------------------------------------------------------
class EtapeDefaut:
    """Étape utilisée quand aucune règle n'est configurée : un admin de l'entité d'origine valide."""
    pk = None
    ordre = 1
    role = Role.ADMIN_DR
    portee = RegleValidation.Portee.ORIGINE

    def get_role_display(self):
        return Role(self.role).label

    def __str__(self):
        return "Validation par un administrateur de l'entité"


def _type_operation(obj):
    return {Affectation: RegleValidation.Operation.AFFECTATION, Mouvement: RegleValidation.Operation.MOUVEMENT,
            Reforme: RegleValidation.Operation.REFORME}[type(obj)]


def _nature(obj):
    if isinstance(obj, Affectation):
        return obj.type
    return getattr(obj, "nature", Nature.DEFINITIVE)


def etapes(obj):
    regles = RegleValidation.objects.filter(type_operation=_type_operation(obj), actif=True).order_by("ordre")
    if _nature(obj) != Nature.PROVISOIRE:
        regles = regles.exclude(uniquement_provisoire=True)
    regles = list(regles)
    return regles or [EtapeDefaut()]


def etape_courante(obj):
    nb = obj.validations.filter(decision=Validation.Decision.APPROUVE).count()
    liste = etapes(obj)
    return liste[nb] if nb < len(liste) else None


def entite_de_portee(obj, etape):
    if etape.portee == RegleValidation.Portee.DESTINATION and getattr(obj, "entite_destination", None):
        return obj.entite_destination
    if etape.portee == RegleValidation.Portee.DG:
        return obj.entite_origine.dg()
    return obj.entite_origine


def peut_valider(user, obj, etape=None):
    etape = etape or etape_courante(obj)
    if etape is None:
        return False
    if user.est_super_admin:
        return True
    return user.a_role(etape.role) and peut_gerer_entite(user, entite_de_portee(obj, etape), roles=[etape.role])


def valideurs(obj, etape=None):
    etape = etape or etape_courante(obj)
    if etape is None:
        return []
    return list(utilisateurs_avec_role([etape.role], entite_de_portee(obj, etape)))


def notifier_validation(obj):
    etape = etape_courante(obj)
    if etape is None:
        return
    notifier(Evenement.VALIDATION_REQUISE, valideurs(obj, etape), {
        "operation": obj, "libelle_operation": LIBELLES_OPERATION[type(obj)],
        "etape": f"{etape.ordre} – {etape.get_role_display()}", "lien": lien(obj)}, objet=obj)


def _enregistrer_validation(obj, user, decision, commentaire):
    etape = etape_courante(obj)
    if etape is None:
        raise OperationErreur("Aucune validation n'est attendue pour cette opération.")
    if not peut_valider(user, obj, etape):
        raise OperationErreur("Vous n'êtes pas habilité à valider cette étape "
                              f"({etape.get_role_display()} – {entite_de_portee(obj, etape)}).")
    Validation.objects.create(
        content_type=ContentType.objects.get_for_model(obj), object_id=obj.pk, etape=etape.ordre,
        regle=etape if etape.pk else None, valideur=user, decision=decision, commentaire=commentaire)
    return etape_courante(obj) is None if decision == Validation.Decision.APPROUVE else False


def _notifier_rejet(obj, user, motif):
    notifier(Evenement.OPERATION_REJETEE, [obj.demandeur] if getattr(obj, "demandeur", None) else [], {
        "operation": obj, "libelle_operation": LIBELLES_OPERATION[type(obj)], "valideur": user,
        "motif": motif, "lien": lien(obj)}, objet=obj)


# ---------------------------------------------------------------------------
# Contrôles de disponibilité
# ---------------------------------------------------------------------------
def controler_disponibilite(equipements, entite_racine=None, pour="affectation", exclure_mouvement=None):
    erreurs = []
    for e in equipements:
        if e.statut in Equipement.STATUTS_BLOQUANTS:
            erreurs.append(f"{e.code_inventaire} est « {e.get_statut_display()} ».")
            continue
        if pour == "affectation" and e.statut in (S.EN_REPARATION, S.EN_PANNE):
            erreurs.append(f"{e.code_inventaire} est « {e.get_statut_display()} » et ne peut pas être affecté.")
        aff = e.affectation_active
        if aff:
            erreurs.append(f"{e.code_inventaire} est déjà affecté ({aff.numero}) : restituez-le d'abord.")
        mvt_qs = e.lignes_mouvement.filter(en_cours=True)
        if exclure_mouvement is not None:
            mvt_qs = mvt_qs.exclude(mouvement=exclure_mouvement)
        ligne = mvt_qs.select_related("mouvement").first()
        if ligne:
            erreurs.append(f"{e.code_inventaire} fait partie du mouvement en cours {ligne.mouvement.numero}.")
        if entite_racine is not None and not e.entite.chemin.startswith(entite_racine.chemin):
            erreurs.append(f"{e.code_inventaire} se trouve à « {e.entite.nom} », hors de « {entite_racine.nom} ». "
                           "Faites d'abord un mouvement de matériel.")
    if erreurs:
        raise OperationErreur(" ".join(erreurs))


def meme_entite(utilisateur, equipement):
    """Un équipement ne s'affecte qu'à un utilisateur de son entité (ou d'une de ses sous-entités)."""
    return bool(utilisateur.entite_id and utilisateur.entite.chemin.startswith(equipement.entite.chemin))


def controler_entite_beneficiaires(beneficiaires, equipements):
    erreurs = []
    for u in beneficiaires:
        for e in equipements:
            if meme_entite(u, e):
                continue
            if not u.entite_id:
                erreurs.append(f"{u} n'est rattaché à aucune entité : renseignez son entité avant de lui affecter "
                               "du matériel.")
            else:
                erreurs.append(f"{e.code_inventaire} appartient à « {e.entite.nom} » alors que {u} est à "
                               f"« {u.entite.nom} » : transférez d'abord l'équipement vers « {u.entite.nom} » "
                               "(bouton « Transférer » de la fiche ou Mouvements & achats).")
    if erreurs:
        raise OperationErreur(" ".join(dict.fromkeys(erreurs)))


# ---------------------------------------------------------------------------
# Affectations
# ---------------------------------------------------------------------------
@transaction.atomic
def creer_affectation(*, entite, type, beneficiaires, equipements, demandeur, motif="", date_debut=None,
                      date_retour_prevue=None, principal=None, accessoires="", observations=""):
    if not equipements:
        raise OperationErreur("Sélectionnez au moins un équipement.")
    if not beneficiaires:
        raise OperationErreur("Sélectionnez au moins un bénéficiaire.")
    if type == Nature.PROVISOIRE and not date_retour_prevue:
        raise OperationErreur("La date de retour prévue est obligatoire pour une affectation provisoire.")
    equipements = list(Equipement.objects.select_for_update().filter(pk__in=[e.pk for e in equipements]))
    controler_disponibilite(equipements, entite, "affectation")
    controler_entite_beneficiaires(beneficiaires, equipements)
    aff = Affectation(entite=entite, type=type, motif=motif, date_debut=date_debut or timezone.localdate(),
                      date_retour_prevue=date_retour_prevue if type == Nature.PROVISOIRE else None,
                      demandeur=demandeur, observations=observations)
    aff.full_clean(exclude=["numero"])
    aff.save()
    principal = principal or beneficiaires[0]
    for u in beneficiaires:
        AffectationBeneficiaire.objects.create(affectation=aff, utilisateur=u, principal=(u.pk == principal.pk))
    try:
        with transaction.atomic():
            for e in equipements:
                AffectationEquipement.objects.create(affectation=aff, equipement=e, etat_remise=e.etat,
                                                     accessoires=accessoires)
    except IntegrityError:
        raise OperationErreur("Un des équipements vient d'être affecté par ailleurs.")
    journaliser(demandeur, aff, "Création de l'affectation")
    notifier_validation(aff)
    return aff


@transaction.atomic
def valider_affectation(aff, user, commentaire=""):
    if aff.statut != Affectation.Statut.EN_ATTENTE:
        raise OperationErreur("Cette affectation n'est pas en attente de validation.")
    complet = _enregistrer_validation(aff, user, Validation.Decision.APPROUVE, commentaire)
    if complet:
        aff.statut = Affectation.Statut.VALIDEE
        aff.save(update_fields=["statut", "updated_at"])
    else:
        notifier_validation(aff)
    journaliser(user, aff, "Validation" + (" finale" if complet else " d'étape"))
    return complet


@transaction.atomic
def rejeter_affectation(aff, user, motif=""):
    if aff.statut != Affectation.Statut.EN_ATTENTE:
        raise OperationErreur("Cette affectation n'est pas en attente de validation.")
    _enregistrer_validation(aff, user, Validation.Decision.REJETE, motif)
    _cloturer_lignes_affectation(aff, Affectation.Statut.ANNULEE)
    journaliser(user, aff, f"Rejet : {motif}")
    _notifier_rejet(aff, user, motif)


@transaction.atomic
def annuler_affectation(aff, user, motif=""):
    if aff.statut not in (Affectation.Statut.EN_ATTENTE, Affectation.Statut.VALIDEE):
        raise OperationErreur("Seule une affectation non encore remise peut être annulée.")
    _cloturer_lignes_affectation(aff, Affectation.Statut.ANNULEE)
    journaliser(user, aff, f"Annulation : {motif}")


def _cloturer_lignes_affectation(aff, statut):
    aff.lignes.update(actif=False)
    aff.statut = statut
    aff.date_fin = timezone.localdate()
    aff.save(update_fields=["statut", "date_fin", "updated_at"])


@transaction.atomic
def remettre_affectation(aff, user):
    """Remise effective du matériel : génère la décharge, passe les équipements en Affecté / Prêté."""
    if aff.statut != Affectation.Statut.VALIDEE:
        raise OperationErreur("L'affectation doit être validée avant la remise du matériel.")
    statut = S.PRETE if aff.type == Nature.PROVISOIRE else S.AFFECTE
    lignes = list(aff.lignes.select_related("equipement__categorie", "equipement__modele", "equipement__entite"))
    for l in lignes:
        if l.equipement.statut in Equipement.STATUTS_BLOQUANTS:
            raise OperationErreur(f"{l.equipement.code_inventaire} n'est plus disponible ({l.equipement.get_statut_display()}).")
    benef = ", ".join(str(b.utilisateur) for b in aff.lignes_beneficiaires.select_related("utilisateur"))
    for l in lignes:
        changer_statut_equipement(l.equipement, statut, user, f"Remis à {benef} ({aff.numero})", aff,
                                  HistoriqueEquipement.Type.AFFECTATION)
    aff.statut = Affectation.Statut.ACTIVE
    aff.save(update_fields=["statut", "updated_at"])
    infos = [
        ("Type d'affectation", aff.get_type_display()),
        ("Bénéficiaire(s)", benef),
        ("Fonction / service", ", ".join(filter(None, {b.utilisateur.fonction for b in aff.lignes_beneficiaires.all()}))),
        ("Entité", aff.entite.libelle_complet),
        ("Date de remise", timezone.localdate().strftime("%d/%m/%Y")),
    ]
    if aff.type == Nature.PROVISOIRE:
        infos.append(("Date de retour prévue", aff.date_retour_prevue.strftime("%d/%m/%Y")))
    if aff.motif:
        infos.append(("Motif", aff.motif))
    doc = generer_document(
        Document.Type.DECHARGE, aff, user, infos,
        [ligne_equipement(l.equipement, etat=l.get_etat_remise_display(), accessoires=l.accessoires) for l in lignes],
        [("etat", "État"), ("accessoires", "Accessoires")])
    journaliser(user, aff, f"Remise du matériel – {doc.numero}")
    notifier(Evenement.AFFECTATION_ACTIVEE, [b.utilisateur for b in aff.lignes_beneficiaires.all()], {
        "affectation": aff, "equipements": [l.equipement for l in lignes], "lien": lien(aff)},
        objet=aff, pieces_jointes=[doc.fichier_pdf])
    return doc


@transaction.atomic
def restituer_affectation(aff, user, retours):
    """retours : {ligne_id: {"etat": ..., "reserves": ...}} pour les lignes restituées."""
    if aff.statut != Affectation.Statut.ACTIVE:
        raise OperationErreur("Seule une affectation active peut être restituée.")
    lignes = list(aff.lignes.filter(actif=True, pk__in=list(retours.keys()))
                  .select_related("equipement__categorie", "equipement__modele", "equipement__entite"))
    if not lignes:
        raise OperationErreur("Sélectionnez au moins un équipement à restituer.")
    aujourd_hui = timezone.localdate()
    for l in lignes:
        r = retours[l.pk]
        l.etat_retour = r.get("etat") or l.equipement.etat
        l.reserves = r.get("reserves", "")
        l.date_retour_effective = aujourd_hui
        l.actif = False
        l.save()
        nouveau = S.EN_PANNE if l.etat_retour == Equipement.Etat.HS else S.EN_STOCK
        changer_statut_equipement(l.equipement, nouveau, user, f"Restitué ({aff.numero})", aff,
                                  HistoriqueEquipement.Type.RESTITUTION, {"etat": l.etat_retour})
    if not aff.lignes.filter(actif=True).exists():
        aff.statut = Affectation.Statut.RESTITUEE
        aff.date_fin = aujourd_hui
        aff.save(update_fields=["statut", "date_fin", "updated_at"])
    benef = ", ".join(str(b.utilisateur) for b in aff.lignes_beneficiaires.select_related("utilisateur"))
    doc = generer_document(
        Document.Type.PV_RESTITUTION, aff, user,
        [("Restitué par", benef), ("Entité", aff.entite.libelle_complet),
         ("Affectation d'origine", f"{aff.numero} du {aff.date_debut:%d/%m/%Y}"),
         ("Date de restitution", aujourd_hui.strftime("%d/%m/%Y")),
         ("Retour partiel", "Oui" if aff.statut == Affectation.Statut.ACTIVE else "Non")],
        [ligne_equipement(l.equipement, etat=l.get_etat_retour_display(), reserves=l.reserves) for l in lignes],
        [("etat", "État au retour"), ("reserves", "Réserves")])
    journaliser(user, aff, f"Restitution – {doc.numero}")
    return doc


@transaction.atomic
def prolonger_affectation(aff, user, nouvelle_date, motif=""):
    if aff.type != Nature.PROVISOIRE or aff.statut not in (Affectation.Statut.ACTIVE, Affectation.Statut.VALIDEE):
        raise OperationErreur("Seul un prêt en cours peut être prolongé.")
    if nouvelle_date <= (aff.date_retour_prevue or aff.date_debut):
        raise OperationErreur("La nouvelle date doit être postérieure à la date de retour actuelle.")
    ancienne = aff.date_retour_prevue
    aff.date_retour_prevue = nouvelle_date
    aff.prolongations += 1
    aff.save(update_fields=["date_retour_prevue", "prolongations", "updated_at"])
    journaliser(user, aff, f"Prolongation du {ancienne:%d/%m/%Y} au {nouvelle_date:%d/%m/%Y}. {motif}")


# ---------------------------------------------------------------------------
# Mouvements entre entités
# ---------------------------------------------------------------------------
@transaction.atomic
def creer_mouvement(*, entite_origine, equipements, demandeur, motif, entite_destination=None,
                    fournisseur_destination=None, nature=Nature.DEFINITIVE, date_retour_prevue=None,
                    transporteur="", observations="", mouvement_origine=None, statut=Mouvement.Statut.BROUILLON):
    if not equipements:
        raise OperationErreur("Sélectionnez au moins un équipement.")
    equipements = list(Equipement.objects.select_for_update().filter(pk__in=[e.pk for e in equipements]))
    controler_disponibilite(equipements, entite_origine, "mouvement")
    m = Mouvement(entite_origine=entite_origine, entite_destination=entite_destination,
                  fournisseur_destination=fournisseur_destination, nature=nature, motif=motif,
                  date_retour_prevue=date_retour_prevue if nature == Nature.PROVISOIRE else None,
                  transporteur=transporteur, observations=observations, demandeur=demandeur,
                  mouvement_origine=mouvement_origine, statut=statut)
    m.full_clean(exclude=["numero", "type"])
    m.save()
    try:
        with transaction.atomic():
            for e in equipements:
                MouvementLigne.objects.create(mouvement=m, equipement=e, etat_depart=e.etat)
    except IntegrityError:
        raise OperationErreur("Un des équipements vient d'être ajouté à un autre mouvement.")
    journaliser(demandeur, m, "Création du mouvement")
    return m


@transaction.atomic
def soumettre_mouvement(m, user):
    if m.statut != Mouvement.Statut.BROUILLON:
        raise OperationErreur("Seul un brouillon peut être soumis.")
    if not m.lignes.exists():
        raise OperationErreur("Le mouvement ne contient aucun équipement.")
    m.statut = Mouvement.Statut.DEMANDE
    m.date_demande = timezone.now()
    m.save(update_fields=["statut", "date_demande", "updated_at"])
    journaliser(user, m, "Demande soumise à validation")
    notifier_validation(m)


@transaction.atomic
def valider_mouvement(m, user, commentaire=""):
    if m.statut != Mouvement.Statut.DEMANDE:
        raise OperationErreur("Ce mouvement n'est pas en attente de validation.")
    complet = _enregistrer_validation(m, user, Validation.Decision.APPROUVE, commentaire)
    if complet:
        m.statut = Mouvement.Statut.VALIDE
        m.save(update_fields=["statut", "updated_at"])
    else:
        notifier_validation(m)
    journaliser(user, m, "Validation" + (" finale" if complet else " d'étape"))
    return complet


@transaction.atomic
def rejeter_mouvement(m, user, motif=""):
    if m.statut != Mouvement.Statut.DEMANDE:
        raise OperationErreur("Ce mouvement n'est pas en attente de validation.")
    _enregistrer_validation(m, user, Validation.Decision.REJETE, motif)
    m.statut = Mouvement.Statut.REJETE
    m.motif_rejet = motif[:300]
    m.save(update_fields=["statut", "motif_rejet", "updated_at"])
    m.lignes.update(en_cours=False)
    journaliser(user, m, f"Rejet : {motif}")
    _notifier_rejet(m, user, motif)


@transaction.atomic
def annuler_mouvement(m, user, motif=""):
    if m.statut not in (Mouvement.Statut.BROUILLON, Mouvement.Statut.DEMANDE, Mouvement.Statut.VALIDE):
        raise OperationErreur("Un mouvement expédié ne peut plus être annulé.")
    m.statut = Mouvement.Statut.ANNULE
    m.save(update_fields=["statut", "updated_at"])
    m.lignes.update(en_cours=False)
    journaliser(user, m, f"Annulation : {motif}")


def _lignes_doc(lignes, avec_reception=False):
    res = []
    for l in lignes:
        extra = {"etat": l.get_etat_depart_display()}
        if avec_reception:
            extra = {"etat": l.get_etat_reception_display() or l.get_etat_depart_display(),
                     "resultat": l.get_resultat_reception_display(), "obs": l.observation}
        res.append(ligne_equipement(l.equipement, **extra))
    return res


@transaction.atomic
def expedier_mouvement(m, user, transporteur=""):
    if m.statut != Mouvement.Statut.VALIDE:
        raise OperationErreur("Le mouvement doit être validé avant l'expédition.")
    lignes = list(m.lignes.select_related("equipement__categorie", "equipement__modele", "equipement__entite"))
    for l in lignes:
        if l.equipement.affectation_active:
            raise OperationErreur(f"{l.equipement.code_inventaire} est affecté ({l.equipement.affectation_active.numero}) : "
                                  "restituez-le avant l'expédition.")
    externe = m.type == Mouvement.Type.EXTERNE
    for l in lignes:
        statut = S.EN_REPARATION if externe else S.EN_TRANSIT
        changer_statut_equipement(l.equipement, statut, user, f"Expédié vers {m.destination_libelle} ({m.numero})",
                                  m, HistoriqueEquipement.Type.MOUVEMENT)
    if transporteur:
        m.transporteur = transporteur
    m.statut = Mouvement.Statut.EN_TRANSIT
    m.date_expedition = timezone.now()
    m.save(update_fields=["statut", "date_expedition", "transporteur", "updated_at"])
    infos = [
        ("Type de mouvement", m.get_type_display()),
        ("Nature", m.get_nature_display() + (f" – retour prévu le {m.date_retour_prevue:%d/%m/%Y}"
                                             if m.date_retour_prevue else "")),
        ("Structure d'origine", m.entite_origine.libelle_complet),
        ("Destination", m.entite_destination.libelle_complet if m.entite_destination else m.destination_libelle),
        ("Motif", m.motif), ("Transporteur / convoyeur", m.transporteur),
        ("Date d'expédition", timezone.localtime(m.date_expedition).strftime("%d/%m/%Y %H:%M")),
    ]
    docs = [generer_document(Document.Type.BON_SORTIE, m, user, infos, _lignes_doc(lignes), [("etat", "État")])]
    if not externe:
        docs.append(generer_document(Document.Type.BON_TRANSFERT, m, user, infos, _lignes_doc(lignes),
                                     [("etat", "État au départ")]))
        dest = destinataires_gestion(m.entite_destination)
    else:
        dest = destinataires_gestion(m.entite_origine)
        if m.fournisseur_destination and m.fournisseur_destination.email:
            dest.append(m.fournisseur_destination.email)
    journaliser(user, m, "Expédition – " + ", ".join(d.numero for d in docs))
    notifier(Evenement.MOUVEMENT_EXPEDIE, dest, {"mouvement": m, "lignes": lignes, "lien": lien(m)},
             objet=m, pieces_jointes=[d.fichier_pdf for d in docs])
    return docs


@transaction.atomic
def receptionner_mouvement(m, user, resultats):
    """resultats : {ligne_id: {"resultat": CONFORME|MANQUANT|ENDOMMAGE, "etat": ..., "observation": ...}}

    Mouvement interne : le matériel passe dans l'entité de destination.
    Mouvement externe : il s'agit du retour du matériel de chez le prestataire.
    """
    from support.services import creer_ticket
    from support.models import Priorite, Ticket

    if m.statut != Mouvement.Statut.EN_TRANSIT:
        raise OperationErreur("Seul un mouvement en transit peut être réceptionné.")
    externe = m.type == Mouvement.Type.EXTERNE
    entite_arrivee = m.entite_origine if externe else m.entite_destination
    lignes = list(m.lignes.select_related("equipement__categorie", "equipement__modele", "equipement__entite"))
    ecarts = []
    for l in lignes:
        r = resultats.get(l.pk) or {}
        l.resultat_reception = r.get("resultat") or MouvementLigne.Resultat.CONFORME
        l.etat_reception = r.get("etat") or l.etat_depart or l.equipement.etat
        l.observation = (r.get("observation") or "")[:300]
        e = l.equipement
        if l.resultat_reception == MouvementLigne.Resultat.MANQUANT:
            ecarts.append(l)
            historiser(e, HistoriqueEquipement.Type.MOUVEMENT, f"MANQUANT à la réception ({m.numero})", m, user)
        else:
            if l.resultat_reception == MouvementLigne.Resultat.ENDOMMAGE:
                ecarts.append(l)
            statut = S.EN_PANNE if (l.resultat_reception == MouvementLigne.Resultat.ENDOMMAGE
                                    or l.etat_reception == Equipement.Etat.HS) else S.EN_STOCK
            changer_statut_equipement(
                e, statut, user, f"Réceptionné à {entite_arrivee.nom} ({m.numero})", m,
                HistoriqueEquipement.Type.MOUVEMENT,
                {"entite": entite_arrivee, "localisation": None, "etat": l.etat_reception})
            l.en_cours = False
        l.save()
    for l in ecarts:
        t = creer_ticket(
            titre=f"Écart à la réception {m.numero} : {l.equipement.code_inventaire} {l.get_resultat_reception_display().lower()}",
            description=(f"Mouvement {m.numero} ({m.entite_origine} → {m.destination_libelle}).\n"
                         f"Équipement : {l.equipement}\nRésultat : {l.get_resultat_reception_display()}\n"
                         f"Observation : {l.observation or '—'}"),
            demandeur=user, entite=entite_arrivee, priorite=Priorite.HAUTE, canal=Ticket.Canal.SYSTEME,
            equipements=[l.equipement], accuse=False)
        l.ticket_litige = t
        l.save(update_fields=["ticket_litige"])
    m.statut = Mouvement.Statut.RECU_AVEC_ECART if ecarts else Mouvement.Statut.RECU
    m.date_reception = timezone.now()
    m.receptionnaire = user
    m.save(update_fields=["statut", "date_reception", "receptionnaire", "updated_at"])
    doc = generer_document(
        Document.Type.PV_RECEPTION, m, user,
        [("Mouvement", f"{m.numero} – {m.get_type_display()}"),
         ("Provenance", m.destination_libelle if externe else m.entite_origine.libelle_complet),
         ("Réceptionné à", entite_arrivee.libelle_complet), ("Réceptionnaire", str(user)),
         ("Date de réception", timezone.localtime(m.date_reception).strftime("%d/%m/%Y %H:%M")),
         ("Écarts", f"{len(ecarts)} écart(s) – tickets de litige ouverts" if ecarts else "Aucun")],
        _lignes_doc(lignes, True), [("etat", "État"), ("resultat", "Résultat"), ("obs", "Observations")])
    journaliser(user, m, f"Réception – {doc.numero}")
    dest = destinataires_gestion(m.entite_origine) + ([m.demandeur] if m.demandeur else [])
    ctx = {"mouvement": m, "ecarts": ecarts, "lien": lien(m)}
    notifier(Evenement.MOUVEMENT_RECU, dest, ctx, objet=m, pieces_jointes=[doc.fichier_pdf])
    if ecarts:
        notifier(Evenement.MOUVEMENT_ECART,
                 destinataires_gestion(m.entite_origine) + destinataires_gestion(entite_arrivee), ctx, objet=m)
    affecter_apres_reception(m, user)
    return doc


@transaction.atomic
def cloturer_mouvement(m, user):
    if m.statut not in (Mouvement.Statut.RECU, Mouvement.Statut.RECU_AVEC_ECART):
        raise OperationErreur("Seul un mouvement reçu peut être clôturé.")
    m.lignes.update(en_cours=False)
    m.statut = Mouvement.Statut.CLOTURE
    m.save(update_fields=["statut", "updated_at"])
    journaliser(user, m, "Clôture")


@transaction.atomic
def creer_retour(m, user):
    """Crée le mouvement de retour d'un mouvement interne provisoire (directement validé)."""
    if m.nature != Nature.PROVISOIRE or m.type == Mouvement.Type.EXTERNE:
        raise OperationErreur("Seul un mouvement interne provisoire donne lieu à un retour.")
    if m.statut not in (Mouvement.Statut.RECU, Mouvement.Statut.RECU_AVEC_ECART, Mouvement.Statut.CLOTURE):
        raise OperationErreur("Le matériel doit avoir été réceptionné avant d'organiser son retour.")
    if m.retours.exclude(statut__in=[Mouvement.Statut.ANNULE, Mouvement.Statut.REJETE]).exists():
        raise OperationErreur("Un mouvement de retour existe déjà.")
    equipements = [l.equipement for l in m.lignes.exclude(resultat_reception=MouvementLigne.Resultat.MANQUANT)]
    retour = creer_mouvement(
        entite_origine=m.entite_destination, entite_destination=m.entite_origine, equipements=equipements,
        demandeur=user, motif=f"Retour du mouvement provisoire {m.numero}", mouvement_origine=m,
        statut=Mouvement.Statut.VALIDE)
    if m.statut != Mouvement.Statut.CLOTURE:
        cloturer_mouvement(m, user)
    return retour


# ---------------------------------------------------------------------------
# Réception d'achats
# ---------------------------------------------------------------------------
@transaction.atomic
def valider_reception(r, user):
    if r.statut != ReceptionAchat.Statut.BROUILLON:
        raise OperationErreur("Cette réception est déjà validée.")
    lignes = list(r.lignes.select_related("categorie", "modele"))
    if not lignes:
        raise OperationErreur("Ajoutez au moins une ligne de matériel.")
    crees, lignes_doc = [], []
    for l in lignes:
        series = l.liste_series()
        for i in range(l.quantite_recue):
            e = Equipement.objects.create(
                categorie=l.categorie, modele=l.modele, numero_serie=series[i] if i < len(series) else "",
                entite=r.entite, statut=S.EN_STOCK, etat=Equipement.Etat.NEUF, fournisseur=r.fournisseur,
                reception=r, date_acquisition=r.date_reception, valeur_acquisition=l.valeur_unitaire,
                fin_garantie=l.fin_garantie)
            historiser(e, HistoriqueEquipement.Type.RECEPTION, f"Réceptionné ({r.numero}) – {r.fournisseur}", r, user)
            crees.append(e)
            lignes_doc.append(ligne_equipement(e, conf="Conforme" if l.conforme else "Non conforme"))
    r.statut = ReceptionAchat.Statut.VALIDEE
    r.receptionne_par = user
    r.save(update_fields=["statut", "receptionne_par", "updated_at"])
    ecarts = [f"{l.categorie} {l.modele or ''} : attendu {l.quantite_attendue}, reçu {l.quantite_recue}"
              for l in lignes if l.quantite_attendue != l.quantite_recue]
    generer_document(
        Document.Type.PV_RECEPTION, r, user,
        [("Fournisseur", str(r.fournisseur)), ("Bon de commande", r.num_bon_commande),
         ("Facture / BL", r.num_facture), ("Date de réception", r.date_reception.strftime("%d/%m/%Y")),
         ("Structure de réception", r.entite.libelle_complet), ("Réceptionnaire", str(user)),
         ("Écarts de quantité", "; ".join(ecarts) or "Aucun")],
        lignes_doc, [("conf", "Conformité")], r.observations)
    journaliser(user, r, f"Validation – {len(crees)} équipement(s) inventorié(s)")
    return crees


# ---------------------------------------------------------------------------
# Réforme
# ---------------------------------------------------------------------------
@transaction.atomic
def soumettre_reforme(rf, user):
    if rf.statut != Reforme.Statut.BROUILLON:
        raise OperationErreur("Seul un brouillon peut être soumis.")
    equipements = [l.equipement for l in rf.lignes.select_related("equipement")]
    if not equipements:
        raise OperationErreur("Ajoutez au moins un équipement.")
    controler_disponibilite(equipements, rf.entite, "reforme")
    rf.statut = Reforme.Statut.DEMANDE
    rf.save(update_fields=["statut", "updated_at"])
    journaliser(user, rf, "Soumise à validation")
    notifier_validation(rf)


@transaction.atomic
def valider_reforme(rf, user, commentaire=""):
    if rf.statut != Reforme.Statut.DEMANDE:
        raise OperationErreur("Cette réforme n'est pas en attente de validation.")
    complet = _enregistrer_validation(rf, user, Validation.Decision.APPROUVE, commentaire)
    if not complet:
        notifier_validation(rf)
        return None
    lignes = list(rf.lignes.select_related("equipement__categorie", "equipement__modele", "equipement__entite"))
    controler_disponibilite([l.equipement for l in lignes], rf.entite, "reforme")
    for l in lignes:
        changer_statut_equipement(l.equipement, S.REFORME, user, f"Réformé ({rf.numero}) – {rf.get_sort_final_display()}",
                                  rf, HistoriqueEquipement.Type.REFORME, {"etat": Equipement.Etat.HS})
    rf.statut = Reforme.Statut.VALIDEE
    rf.save(update_fields=["statut", "updated_at"])
    doc = generer_document(
        Document.Type.PV_REFORME, rf, user,
        [("Structure", rf.entite.libelle_complet), ("Date", rf.date.strftime("%d/%m/%Y")), ("Motif", rf.motif),
         ("Sort final", rf.get_sort_final_display()), ("Membres de la commission", rf.membres_commission)],
        [ligne_equipement(l.equipement, acq=l.equipement.date_acquisition.strftime("%d/%m/%Y")
                          if l.equipement.date_acquisition else "", vr=l.valeur_residuelle) for l in lignes],
        [("acq", "Acquis le"), ("vr", "Valeur résiduelle")])
    journaliser(user, rf, f"Validation – {doc.numero}")
    return doc


@transaction.atomic
def rejeter_reforme(rf, user, motif=""):
    if rf.statut != Reforme.Statut.DEMANDE:
        raise OperationErreur("Cette réforme n'est pas en attente de validation.")
    _enregistrer_validation(rf, user, Validation.Decision.REJETE, motif)
    rf.statut = Reforme.Statut.REJETEE
    rf.save(update_fields=["statut", "updated_at"])
    journaliser(user, rf, f"Rejet : {motif}")


def generer_fiche_intervention(intervention, user):
    e = intervention.equipement
    return generer_document(
        Document.Type.FICHE_INTERVENTION, intervention, user,
        [("Ticket", intervention.ticket.numero if intervention.ticket else "—"),
         ("Technicien", str(intervention.technicien)),
         ("Date", timezone.localtime(intervention.date).strftime("%d/%m/%Y %H:%M")),
         ("Durée", f"{intervention.duree_min} min"), ("Pièces remplacées", intervention.pieces_remplacees)],
        [ligne_equipement(e)] if e else [], [], intervention.description)


# ---------------------------------------------------------------------------
# Affectation rapide (bouton de la fiche équipement)
# ---------------------------------------------------------------------------
@transaction.atomic
def affecter_rapidement(equipement, beneficiaire, user, type=Nature.DEFINITIVE, date_retour_prevue=None, motif=""):
    """Crée l'affectation, la valide si l'utilisateur en a le droit (ou si aucune validation n'est requise),
    puis enregistre la remise du matériel (décharge). `equipement` peut être une liste (même entité).
    Renvoie (affectation, message)."""
    equipements = list(equipement) if isinstance(equipement, (list, tuple)) else [equipement]
    equipement = equipements[0]
    aff = creer_affectation(entite=equipement.entite, type=type, beneficiaires=[beneficiaire],
                            equipements=equipements, demandeur=user, motif=motif or "Affectation rapide",
                            date_retour_prevue=date_retour_prevue)
    while aff.statut == Affectation.Statut.EN_ATTENTE and etape_courante(aff) is not None and peut_valider(user, aff):
        valider_affectation(aff, user, "Validée lors de l'affectation rapide")
        aff.refresh_from_db()
    if aff.statut == Affectation.Statut.VALIDEE:
        doc = remettre_affectation(aff, user)
        quoi = equipement.code_inventaire if len(equipements) == 1 else f"{len(equipements)} équipements"
        return aff, f"{quoi} affecté(s) à {beneficiaire} ({aff.numero}, décharge {doc.numero})."
    attente = ", ".join(str(u) for u in valideurs(aff)) or "un valideur"
    return aff, f"Affectation {aff.numero} créée : en attente de validation par {attente}."


@transaction.atomic
def restituer_rapidement(equipement, user, etat=None, reserves=""):
    """Restitue l'équipement de son affectation active (retour en stock, ou en panne s'il est hors service)."""
    ligne = (AffectationEquipement.objects.select_related("affectation")
             .filter(equipement=equipement, actif=True, affectation__statut=Affectation.Statut.ACTIVE).first())
    if ligne is None:
        raise OperationErreur(f"{equipement.code_inventaire} n'a pas d'affectation active à restituer.")
    doc = restituer_affectation(ligne.affectation, user, {ligne.pk: {"etat": etat or equipement.etat,
                                                                     "reserves": reserves}})
    return ligne.affectation, doc


@transaction.atomic
def transferer_rapidement(equipement, destination, user, motif="", date_prevue=None, beneficiaire=None, etat=None):
    """Demande de transfert de l'équipement vers une autre entité (mouvement soumis à validation).

    `beneficiaire` : prochaine affectation, faite automatiquement à la réception (utilisateur de la destination).
    `etat` : état de l'équipement au départ (mis à jour sur la fiche et noté sur le mouvement)."""
    if destination is None or destination.pk == equipement.entite_id:
        raise OperationErreur("Choisissez une entité de destination différente de l'entité actuelle.")
    if not motif.strip():
        raise OperationErreur("Le motif du transfert est obligatoire.")
    if date_prevue and date_prevue < timezone.localdate():
        raise OperationErreur("La date de transfert ne peut pas être dans le passé.")
    if beneficiaire is not None and not (beneficiaire.entite_id and beneficiaire.entite.chemin.startswith(destination.chemin)):
        raise OperationErreur(f"{beneficiaire} n'appartient pas à « {destination.nom} » : choisissez un utilisateur "
                              "de l'entité de destination pour la prochaine affectation.")
    if etat and etat in Equipement.Etat.values and etat != equipement.etat:
        avant = equipement.get_etat_display()
        equipement.etat = etat
        equipement.save(update_fields=["etat", "updated_at"])
        historiser(equipement, HistoriqueEquipement.Type.MODIFICATION,
                   f"État au départ du transfert : {avant} → {equipement.get_etat_display()}", user=user)
    m = creer_mouvement(entite_origine=equipement.entite, entite_destination=destination, equipements=[equipement],
                        demandeur=user, motif=motif.strip())
    Mouvement.objects.filter(pk=m.pk).update(date_prevue=date_prevue, beneficiaire_prevu=beneficiaire)
    m.date_prevue, m.beneficiaire_prevu = date_prevue, beneficiaire
    soumettre_mouvement(m, user)
    return m


def affecter_apres_reception(m, user):
    """Prochaine affectation prévue lors du transfert : faite dès la réception (matériel reçu en stock)."""
    benef = m.beneficiaire_prevu
    if benef is None or m.type == Mouvement.Type.EXTERNE:
        return None
    recus = [l.equipement for l in m.lignes.select_related("equipement__entite")
             if l.resultat_reception == MouvementLigne.Resultat.CONFORME and l.equipement.statut == S.EN_STOCK]
    if not recus:
        return None
    try:
        with transaction.atomic():
            _, message = affecter_rapidement(recus, benef, user, Nature.DEFINITIVE,
                                             motif=f"Affectation prévue au transfert {m.numero}")
    except OperationErreur as err:
        message = f"Affectation prévue à {benef} non faite : {err}"
    journaliser(user, m, message)
    return message
