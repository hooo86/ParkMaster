"""Suppression d'un utilisateur : ses affectations sont clôturées (matériel conservé et remis en stock) et restent
dans l'historique des équipements avec son nom. Les groupes standard suivent les rôles."""
from django.db.models.signals import post_delete, post_save, pre_delete
from django.dispatch import receiver
from django.utils import timezone

from .models import Utilisateur, UtilisateurRole


@receiver(pre_delete, sender=Utilisateur, dispatch_uid="avant-suppression-utilisateur")
def avant_suppression_utilisateur(sender, instance, **kwargs):
    from inventaire.models import Equipement, HistoriqueEquipement
    from operations.models import Affectation, AffectationBeneficiaire, AffectationEquipement

    S, A = Equipement.Statut, Affectation.Statut
    aujourd_hui = timezone.localdate()
    for ligne in AffectationBeneficiaire.objects.filter(utilisateur=instance).select_related("affectation"):
        aff = ligne.affectation
        if not ligne.nom:  # nom conservé pour l'historique
            AffectationBeneficiaire.objects.filter(pk=ligne.pk).update(nom=str(instance)[:200])
        if aff.statut not in Affectation.STATUTS_OUVERTS:
            continue  # affectation déjà terminée : elle reste telle quelle dans l'historique
        autres = aff.lignes_beneficiaires.exclude(pk=ligne.pk).filter(utilisateur__isnull=False)
        if autres.exists():
            # Affectation partagée : elle continue pour les autres bénéficiaires
            if ligne.principal and not autres.filter(principal=True).exists():
                AffectationBeneficiaire.objects.filter(pk=autres.order_by("pk").first().pk).update(principal=True)
            continue
        for le in AffectationEquipement.objects.filter(affectation=aff, actif=True).select_related("equipement"):
            e = le.equipement
            encore_affecte = AffectationEquipement.objects.filter(equipement=e, actif=True).exclude(affectation=aff).exists()
            if e.statut in (S.AFFECTE, S.PRETE) and not encore_affecte:
                e.statut = S.EN_STOCK
                e.save()
            HistoriqueEquipement.objects.create(
                equipement=e, type_evenement=HistoriqueEquipement.Type.RESTITUTION,
                description=f"Affectation {aff.numero} clôturée : compte de {instance} supprimé. Matériel conservé"
                            + (", remis en stock" if not encore_affecte else ""))
        AffectationEquipement.objects.filter(affectation=aff, actif=True).update(actif=False,
                                                                                 date_retour_effective=aujourd_hui)
        Affectation.objects.filter(pk=aff.pk).update(
            statut=A.RESTITUEE if aff.statut == A.ACTIVE else A.ANNULEE, date_fin=aujourd_hui,
            observations=(aff.observations + "\n" if aff.observations else "") + f"Clôturée : compte de {instance} supprimé.")


@receiver(post_save, sender=UtilisateurRole, dispatch_uid="role-vers-groupe")
@receiver(post_delete, sender=UtilisateurRole, dispatch_uid="role-retire-groupe")
def role_vers_groupe(sender, instance, **kwargs):
    """Les groupes standard suivent les rôles de l'utilisateur."""
    from .groupes import synchroniser_groupes
    u = Utilisateur.objects.filter(pk=instance.utilisateur_id).first()
    if u is not None:
        synchroniser_groupes(u)
