"""Transfert de tout ce qui est attribué à un utilisateur vers un autre (avant suppression ou départ)."""
from django.db import transaction


def resume(utilisateur):
    """Ce qui serait transféré : affichage dans l'écran de suppression."""
    from inventaire.models import LicenceAttribution
    from operations.models import Affectation, AffectationEquipement
    from support.models import Ticket
    affs = Affectation.objects.filter(lignes_beneficiaires__utilisateur=utilisateur,
                                      statut=Affectation.Statut.ACTIVE).distinct()
    return {
        "affectations": affs.count(),
        "equipements": AffectationEquipement.objects.filter(affectation__in=affs, actif=True).count(),
        "licences": LicenceAttribution.objects.filter(utilisateur=utilisateur, date_retrait__isnull=True).count(),
        "tickets": Ticket.objects.filter(assigne_a=utilisateur, statut__in=Ticket.STATUTS_OUVERTS).count(),
    }


@transaction.atomic
def transferer(source, cible, par=None):
    """Affectations (bénéficiaire), licences attribuées, tickets ouverts assignés et groupes de support
    de `source` passent à `cible`. Renvoie le nombre d'éléments transférés par type."""
    from inventaire.models import HistoriqueEquipement, LicenceAttribution
    from operations.models import AffectationBeneficiaire, AffectationEquipement
    from support.models import Ticket

    if source.pk == cible.pk:
        raise ValueError("L'utilisateur destinataire doit être différent.")
    n = {"affectations": 0, "licences": 0, "tickets": 0}
    for ligne in AffectationBeneficiaire.objects.filter(utilisateur=source).select_related("affectation"):
        aff = ligne.affectation
        deja = AffectationBeneficiaire.objects.filter(affectation=aff, utilisateur=cible).first()
        if deja:
            if ligne.principal and not deja.principal:
                AffectationBeneficiaire.objects.filter(pk=deja.pk).update(principal=True)
            ligne.delete()
        else:
            AffectationBeneficiaire.objects.filter(pk=ligne.pk).update(utilisateur=cible)
        n["affectations"] += 1
        for le in AffectationEquipement.objects.filter(affectation=aff, actif=True).select_related("equipement"):
            HistoriqueEquipement.objects.create(
                equipement=le.equipement, type_evenement=HistoriqueEquipement.Type.AFFECTATION,
                description=f"Affectation {aff.numero} transférée de {source} à {cible}",
                utilisateur=par if getattr(par, "pk", None) else None)
    for attr in LicenceAttribution.objects.filter(utilisateur=source, date_retrait__isnull=True):
        if attr.equipement_id or not LicenceAttribution.objects.filter(licence=attr.licence, utilisateur=cible,
                                                                        date_retrait__isnull=True).exists():
            LicenceAttribution.objects.filter(pk=attr.pk).update(utilisateur=cible)
            n["licences"] += 1
    n["tickets"] = Ticket.objects.filter(assigne_a=source, statut__in=Ticket.STATUTS_OUVERTS).update(assigne_a=cible)
    for groupe in source.groupes_support.all():
        groupe.membres.add(cible)
    return n
