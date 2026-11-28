"""Génération des documents PDF numérotés (décharge, PV, bons...)."""
import io

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.files.base import ContentFile
from django.template.loader import render_to_string
from django.utils import timezone
from xhtml2pdf import pisa

from core.models import SequenceNumero
from .models import Document, ModeleDocument

T = Document.Type

DEFAUTS = {
    T.DECHARGE: {
        "titre": "DÉCHARGE DE MATÉRIEL INFORMATIQUE",
        "mentions": "Je soussigné(e) reconnais avoir reçu le matériel désigné ci-dessus en bon état de "
                    "fonctionnement. Je m'engage à en faire un usage strictement professionnel, à en prendre soin "
                    "et à le restituer à la première demande ou à la fin de l'affectation.",
        "signataires": ["Le bénéficiaire", "Le service informatique"],
    },
    T.PV_RECEPTION: {
        "titre": "PROCÈS-VERBAL DE RÉCEPTION",
        "mentions": "Le matériel désigné ci-dessus a été réceptionné et contrôlé. Les réserves éventuelles sont "
                    "mentionnées dans la colonne « Observations ».",
        "signataires": ["Le réceptionnaire", "Le livreur / l'expéditeur", "Le responsable de la structure"],
    },
    T.BON_SORTIE: {
        "titre": "BON DE SORTIE DE MATÉRIEL",
        "mentions": "Le matériel désigné ci-dessus est autorisé à sortir de la structure pour le motif indiqué.",
        "signataires": ["Le demandeur", "Le responsable de la structure", "Le transporteur"],
    },
    T.BON_TRANSFERT: {
        "titre": "BON DE TRANSFERT INTER-STRUCTURES",
        "mentions": "Le matériel désigné ci-dessus est transféré de la structure d'origine vers la structure de "
                    "destination. La structure de destination en assume la garde dès réception.",
        "signataires": ["Structure d'origine", "Transporteur", "Structure de destination"],
    },
    T.PV_RESTITUTION: {
        "titre": "PROCÈS-VERBAL DE RESTITUTION",
        "mentions": "Le matériel désigné ci-dessus a été restitué au service informatique dans l'état indiqué.",
        "signataires": ["L'utilisateur", "Le service informatique"],
    },
    T.PV_REFORME: {
        "titre": "PROCÈS-VERBAL DE RÉFORME",
        "mentions": "La commission de réforme, après examen, prononce la réforme du matériel désigné ci-dessus.",
        "signataires": ["Le président de la commission", "Membre", "Membre"],
    },
    T.FICHE_INTERVENTION: {
        "titre": "FICHE D'INTERVENTION",
        "mentions": "",
        "signataires": ["Le technicien", "L'utilisateur"],
    },
}


def config_modele(type_doc):
    base = dict(DEFAUTS[type_doc])
    base["entete"] = [settings.APP_NOM]
    m = ModeleDocument.objects.filter(type_document=type_doc, actif=True).first()
    if m:
        base["titre"] = m.titre or base["titre"]
        if m.entete.strip():
            base["entete"] = [l for l in m.entete.splitlines() if l.strip()]
        if m.mentions.strip():
            base["mentions"] = m.mentions
        if m.liste_signataires():
            base["signataires"] = m.liste_signataires()
    return base


def ligne_equipement(e, **extra):
    return {
        "code": e.code_inventaire,
        "designation": f"{e.categorie.libelle} {e.modele or ''}".strip(),
        "serie": e.numero_serie or "—",
        **extra,
    }


def rendre_pdf(html):
    tampon = io.BytesIO()
    resultat = pisa.CreatePDF(src=html, dest=tampon, encoding="utf-8")
    if resultat.err:
        raise RuntimeError("Erreur lors de la génération du PDF")
    return tampon.getvalue()


def generer_document(type_doc, objet, utilisateur, infos, lignes, colonnes=None, texte_libre=""):
    """Crée le Document (numéro + PDF) rattaché à `objet`.

    infos   : liste de (libellé, valeur) affichée en tête
    lignes  : liste de dict (code, designation, serie, + colonnes supplémentaires)
    colonnes: liste de (clé, libellé) supplémentaires
    """
    numero = SequenceNumero.prochain(Document.PREFIXES[type_doc])
    cfg = config_modele(type_doc)
    html = render_to_string("documents/pdf.html", {
        "cfg": cfg, "numero": numero, "date": timezone.localtime(), "infos": infos,
        "lignes": lignes, "colonnes": colonnes or [], "texte_libre": texte_libre,
        "reference": getattr(objet, "numero", ""), "utilisateur": utilisateur,
    })
    doc = Document(
        numero=numero, type=type_doc, content_type=ContentType.objects.get_for_model(objet),
        object_id=objet.pk, genere_par=utilisateur if getattr(utilisateur, "pk", None) else None,
    )
    doc.fichier_pdf.save(f"{numero}.pdf", ContentFile(rendre_pdf(html)), save=False)
    doc.save()
    return doc
