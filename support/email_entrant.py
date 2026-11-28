"""Signalement par e-mail : relève de la boîte support (IMAP) et création / mise à jour des tickets."""
import hashlib
import imaplib
import logging
import re
from email import message_from_bytes, policy
from email.utils import parseaddr

from django.core.files.base import ContentFile
from django.db import transaction
from django.utils.html import strip_tags

from comptes.models import Utilisateur
from core.models import Parametre
from .models import CategorieTicket, EmailEntrant, Priorite, Ticket, TicketCommentaire
from .services import commenter, creer_ticket

log = logging.getLogger("parcinfo.email")

RE_NUMERO = re.compile(r"\[?\b(TK-\d{4}-\d{3,})\b\]?", re.I)
RE_MOT_CLE = re.compile(r"\[([A-Za-zÀ-ÿ_\-]+)\]")
MOTS_PRIORITE = {"URGENT": Priorite.HAUTE, "CRITIQUE": Priorite.CRITIQUE, "BLOQUANT": Priorite.CRITIQUE}
SEPARATEURS_REPONSE = [
    re.compile(r"^-{2,}\s*(Original Message|Message d'origine|Message original)\s*-{2,}", re.I | re.M),
    re.compile(r"^(Le|On) .{5,120}(a écrit|wrote)\s*:\s*$", re.I | re.M),
    re.compile(r"^(De|From)\s*:.*$\n^(Envoyé|Sent|Date)\s*:", re.I | re.M),
    re.compile(r"^_{10,}\s*$", re.M),
]
EXPEDITEURS_IGNORES = ("mailer-daemon", "postmaster", "no-reply", "noreply", "ne-pas-repondre")


def est_auto(msg, expediteur):
    if (msg.get("Auto-Submitted", "no").lower() != "no" or msg.get("X-Autoreply") or msg.get("X-Autorespond")
            or msg.get("X-ParcInfo-Evenement")):
        return True
    if msg.get("Precedence", "").lower() in ("bulk", "junk", "list", "auto_reply"):
        return True
    local = expediteur.split("@")[0].lower()
    if any(x in local for x in EXPEDITEURS_IGNORES):
        return True
    nos_adresses = {str(Parametre.get("SUPPORT_EMAIL") or "").lower(), str(Parametre.get("DEFAULT_FROM_EMAIL") or "").lower(),
                    str(Parametre.get("IMAP_USER") or "").lower()}
    return expediteur.lower() in nos_adresses


def extraire_corps(msg):
    partie = msg.get_body(preferencelist=("plain", "html"))
    if partie is None:
        return ""
    try:
        texte = partie.get_content()
    except Exception:
        texte = partie.get_payload(decode=True).decode("utf-8", errors="replace")
    if partie.get_content_type() == "text/html":
        texte = re.sub(r"<(br|/p|/div)[^>]*>", "\n", texte, flags=re.I)
        texte = strip_tags(texte)
    return texte.replace("\r\n", "\n").strip()


def retirer_citation(texte):
    fin = len(texte)
    for rx in SEPARATEURS_REPONSE:
        m = rx.search(texte)
        if m:
            fin = min(fin, m.start())
    texte = texte[:fin]
    lignes = [l for l in texte.splitlines() if not l.lstrip().startswith(">")]
    return "\n".join(lignes).strip()


def pieces_jointes(msg):
    fichiers = []
    for part in msg.iter_attachments():
        nom = part.get_filename()
        if not nom:
            continue
        contenu = part.get_payload(decode=True)
        if contenu and len(contenu) <= 10 * 1024 * 1024:
            f = ContentFile(contenu, name=nom[:200])
            f.content_type = part.get_content_type()
            fichiers.append(f)
    return fichiers


def analyser_objet(objet):
    priorite, categorie = Priorite.NORMALE, None
    for mot in RE_MOT_CLE.findall(objet or ""):
        mot_u = mot.upper()
        if mot_u in MOTS_PRIORITE:
            priorite = MOTS_PRIORITE[mot_u]
        else:
            categorie = CategorieTicket.objects.filter(mot_cle_email__iexact=mot_u).first() or categorie
    titre = RE_MOT_CLE.sub("", objet or "").strip() or "(sans objet)"
    return titre, priorite, categorie


@transaction.atomic
def traiter_message(brut: bytes):
    msg = message_from_bytes(brut, policy=policy.default)
    message_id = (msg.get("Message-ID") or "").strip() or "sans-id-" + hashlib.sha256(brut).hexdigest()
    if EmailEntrant.objects.filter(message_id=message_id[:300]).exists():
        return None
    nom, expediteur = parseaddr(str(msg.get("From", "")))
    objet = str(msg.get("Subject", "") or "")
    corps_complet = extraire_corps(msg)
    em = EmailEntrant(message_id=message_id[:300], in_reply_to=str(msg.get("In-Reply-To", ""))[:300],
                      expediteur=expediteur[:254], nom_expediteur=nom[:200], objet=objet[:500], corps=corps_complet)

    if not expediteur or est_auto(msg, expediteur):
        em.statut = EmailEntrant.Statut.IGNORE
        em.save()
        return em

    utilisateur = Utilisateur.objects.filter(email__iexact=expediteur, is_active=True).first()
    fichiers = pieces_jointes(msg)
    m = RE_NUMERO.search(objet)
    ticket = Ticket.objects.filter(numero__iexact=m.group(1)).first() if m else None

    if ticket is not None:
        em.statut, em.ticket = EmailEntrant.Statut.TRAITE, ticket
        em.save()
        commenter(ticket, utilisateur, retirer_citation(corps_complet) or "(message vide)",
                  source=TicketCommentaire.Source.EMAIL, email=em, auteur_email=expediteur, pieces=fichiers)
        return em

    if utilisateur is None:
        em.statut = EmailEntrant.Statut.A_QUALIFIER
        em.save()
        return em

    titre, priorite, categorie = analyser_objet(objet)
    ticket = creer_ticket(titre=titre, description=corps_complet or "(message vide)", demandeur=utilisateur,
                          categorie=categorie, priorite=priorite, canal=Ticket.Canal.EMAIL, pieces=fichiers,
                          message_id=message_id)
    em.statut, em.ticket = EmailEntrant.Statut.TRAITE, ticket
    em.save()
    return em


@transaction.atomic
def qualifier(email_entrant, user, demandeur=None, entite=None, categorie=None, priorite=Priorite.NORMALE):
    """Transforme un e-mail d'expéditeur inconnu en ticket."""
    titre, prio_objet, cat_objet = analyser_objet(email_entrant.objet)
    ticket = creer_ticket(
        titre=titre, description=email_entrant.corps or "(message vide)", demandeur=demandeur,
        email_demandeur="" if demandeur else email_entrant.expediteur, categorie=categorie or cat_objet,
        priorite=priorite or prio_objet, canal=Ticket.Canal.EMAIL, entite=entite, createur=user,
        message_id=email_entrant.message_id)
    email_entrant.ticket = ticket
    email_entrant.statut = EmailEntrant.Statut.TRAITE
    email_entrant.save(update_fields=["ticket", "statut"])
    return ticket


def relever_boite():
    """Lit les messages non lus de la boîte support et les traite. Retourne des statistiques."""
    stats = {"lus": 0, "tickets": 0, "reponses": 0, "a_qualifier": 0, "ignores": 0, "erreurs": 0}
    hote = Parametre.get("IMAP_HOST")
    if not hote:
        raise RuntimeError("IMAP_HOST n'est pas configuré.")
    classe = imaplib.IMAP4_SSL if Parametre.get("IMAP_SSL") else imaplib.IMAP4
    imap = classe(hote, Parametre.get("IMAP_PORT"))
    try:
        imap.login(Parametre.get("IMAP_USER"), Parametre.get("IMAP_PASSWORD"))
        imap.select(Parametre.get("IMAP_FOLDER") or "INBOX")
        typ, data = imap.search(None, "UNSEEN")
        for num in data[0].split():
            typ, msg_data = imap.fetch(num, "(RFC822)")
            if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                continue
            stats["lus"] += 1
            try:
                em = traiter_message(msg_data[0][1])
                if em is None:
                    pass
                elif em.statut == EmailEntrant.Statut.IGNORE:
                    stats["ignores"] += 1
                elif em.statut == EmailEntrant.Statut.A_QUALIFIER:
                    stats["a_qualifier"] += 1
                elif em.ticket and em.ticket.email_message_id == em.message_id:
                    stats["tickets"] += 1
                else:
                    stats["reponses"] += 1
            except Exception as exc:
                stats["erreurs"] += 1
                log.exception("Erreur de traitement du message %s : %s", num, exc)
            imap.store(num, "+FLAGS", "\\Seen")
    finally:
        try:
            imap.logout()
        except Exception:
            pass
    return stats
