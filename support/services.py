"""Logique métier des tickets de support."""
import mimetypes

from django.contrib.contenttypes.models import ContentType
from django.db import transaction
from django.utils import timezone

from comptes.models import Role
from core.models import PieceJointe
from notifications.models import Evenement
from notifications.services import notifier, utilisateurs_avec_role
from operations.services import lien
from .models import Priorite, Ticket, TicketCommentaire, TicketHistorique


def ajouter_pieces(objet, fichiers, user=None):
    ct = ContentType.objects.get_for_model(objet)
    for f in fichiers or []:
        PieceJointe.objects.create(
            content_type=ct, object_id=objet.pk, fichier=f, nom=getattr(f, "name", "fichier")[:255],
            taille=getattr(f, "size", 0) or 0,
            type_mime=getattr(f, "content_type", None) or mimetypes.guess_type(getattr(f, "name", ""))[0] or "",
            ajoute_par=user if getattr(user, "pk", None) else None)


def equipe_support(ticket):
    if ticket.groupe:
        dest = ticket.groupe.emails()
        if dest:
            return dest
    return list(utilisateurs_avec_role([Role.TECHNICIEN, Role.ADMIN_DR], ticket.entite))


def _historiser(ticket, champ, avant, apres, user):
    TicketHistorique.objects.create(ticket=ticket, champ=champ, ancienne_valeur=str(avant or "")[:300],
                                    nouvelle_valeur=str(apres or "")[:300],
                                    utilisateur=user if getattr(user, "pk", None) else None)


@transaction.atomic
def creer_ticket(*, titre, description, demandeur=None, email_demandeur="", categorie=None,
                 priorite=Priorite.NORMALE, canal=Ticket.Canal.PORTAIL, entite=None, equipements=None,
                 createur=None, pieces=None, accuse=True, message_id=""):
    if entite is None and demandeur is not None:
        entite = demandeur.entite
    t = Ticket(titre=titre[:250], description=description, demandeur=demandeur, email_demandeur=email_demandeur,
               categorie=categorie, priorite=priorite, canal=canal, entite=entite, email_message_id=message_id[:300])
    if createur is not None and getattr(createur, "pk", None):
        t.created_by = createur
    t.save()
    if equipements:
        t.equipements.set(equipements)
    ajouter_pieces(t, pieces, createur or demandeur)
    _historiser(t, "création", "", f"{t.get_canal_display()}", createur or demandeur)
    if accuse and canal != Ticket.Canal.SYSTEME:
        notifier(Evenement.TICKET_ACCUSE, [t.email_contact], {"ticket": t, "lien": lien(t)}, objet=t)
    notifier(Evenement.TICKET_CREE, equipe_support(t), {"ticket": t, "lien": lien(t)}, objet=t)
    return t


@transaction.atomic
def assigner(ticket, technicien, user):
    avant = ticket.assigne_a
    if avant == technicien:
        return
    ticket.assigne_a = technicien
    if ticket.statut == Ticket.Statut.NOUVEAU and technicien:
        _historiser(ticket, "statut", ticket.get_statut_display(), Ticket.Statut.ASSIGNE.label, user)
        ticket.statut = Ticket.Statut.ASSIGNE
    ticket.save()
    _historiser(ticket, "assigné à", avant, technicien, user)
    if technicien and technicien != user:
        notifier(Evenement.TICKET_ASSIGNE, [technicien], {"ticket": ticket, "lien": lien(ticket)}, objet=ticket)


@transaction.atomic
def changer_statut(ticket, statut, user, message=""):
    if statut == ticket.statut:
        return
    _historiser(ticket, "statut", ticket.get_statut_display(), Ticket.Statut(statut).label, user)
    ticket.statut = statut
    now = timezone.now()
    if statut == Ticket.Statut.RESOLU:
        ticket.date_resolution = now
    elif statut == Ticket.Statut.CLOTURE:
        ticket.date_cloture = now
        ticket.date_resolution = ticket.date_resolution or now
    elif statut in Ticket.STATUTS_OUVERTS:
        ticket.date_resolution = None
        ticket.date_cloture = None
    if statut in (Ticket.Statut.EN_COURS, Ticket.Statut.RESOLU) and not ticket.date_premiere_reponse:
        ticket.date_premiere_reponse = now
    ticket.save()
    if statut == Ticket.Statut.RESOLU:
        notifier(Evenement.TICKET_RESOLU, [ticket.email_contact],
                 {"ticket": ticket, "message": message, "lien": lien(ticket)}, objet=ticket)


@transaction.atomic
def modifier(ticket, user, **champs):
    """Modifie priorité / catégorie / groupe... avec historique."""
    for champ, valeur in champs.items():
        avant = getattr(ticket, champ)
        if avant != valeur:
            setattr(ticket, champ, valeur)
            _historiser(ticket, ticket._meta.get_field(champ).verbose_name, avant, valeur, user)
    if "priorite" in champs:
        ticket.sla = None  # recalcul de l'échéance
    ticket.save()


@transaction.atomic
def commenter(ticket, auteur, contenu, interne=False, source=TicketCommentaire.Source.WEB, email=None,
              auteur_email="", pieces=None):
    c = TicketCommentaire.objects.create(ticket=ticket, auteur=auteur if getattr(auteur, "pk", None) else None,
                                         auteur_email=auteur_email, contenu=contenu, interne=interne,
                                         source=source, email=email)
    ajouter_pieces(ticket, pieces, auteur)
    est_demandeur = (auteur is not None and auteur == ticket.demandeur) or (
        auteur is None and auteur_email and auteur_email.lower() == (ticket.email_demandeur or "").lower())
    nom_auteur = str(auteur) if auteur else auteur_email
    if interne:
        return c
    if est_demandeur:
        if ticket.statut in (Ticket.Statut.RESOLU, Ticket.Statut.EN_ATTENTE):
            changer_statut(ticket, Ticket.Statut.EN_COURS, auteur)
        dest = [ticket.assigne_a] if ticket.assigne_a else equipe_support(ticket)
        notifier(Evenement.TICKET_REPONSE, dest,
                 {"ticket": ticket, "message": contenu, "auteur": nom_auteur, "lien": lien(ticket)}, objet=ticket)
    else:
        if not ticket.date_premiere_reponse:
            ticket.date_premiere_reponse = timezone.now()
            ticket.save(update_fields=["date_premiere_reponse"])
        notifier(Evenement.TICKET_REPONSE, [ticket.email_contact],
                 {"ticket": ticket, "message": contenu, "auteur": nom_auteur, "lien": lien(ticket)}, objet=ticket)
    return c
