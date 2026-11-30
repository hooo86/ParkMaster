"""Alertes planifiées (à lancer chaque jour / chaque heure : `manage.py envoyer_alertes`)."""
from datetime import timedelta

from django.conf import settings
from django.urls import reverse
from django.utils import timezone

from comptes.models import Role
from .models import Evenement, RegleAlerte
from .services import destinataires_gestion, notifier, utilisateurs_avec_role

URL = lambda nom, *args: settings.APP_URL.rstrip("/") + reverse(nom, args=args)  # noqa: E731


def alertes_prets(aujourd_hui):
    from operations.models import Affectation, Nature
    params, extras = RegleAlerte.config(RegleAlerte.Code.PRET)
    if params is None:
        return 0
    n = 0
    qs = Affectation.objects.filter(type=Nature.PROVISOIRE, statut=Affectation.Statut.ACTIVE,
                                    date_retour_prevue__isnull=False).select_related("entite")
    for aff in qs:
        jours = (aff.date_retour_prevue - aujourd_hui).days
        benef = [b.utilisateur for b in aff.lignes_beneficiaires.select_related("utilisateur")]
        equip = [l.equipement for l in aff.lignes.filter(actif=True).select_related("equipement__categorie", "equipement__modele")]
        ctx = {"affectation": aff, "equipements": equip, "lien": URL("affectation_detail", aff.pk),
               "beneficiaires": ", ".join(map(str, benef))}
        gestion = destinataires_gestion(aff.entite) + extras
        if jours in params.get("jours_avant", []):
            ctx["jours"] = jours
            n += notifier(Evenement.PRET_ECHEANCE, benef + gestion, ctx, aff, cle_dedup=f"pret-{aff.pk}-J{jours}-{aff.date_retour_prevue}")
        elif jours < 0:
            retard = -jours
            ctx["jours"] = retard
            # relance quotidienne au bénéficiaire
            n += notifier(Evenement.PRET_DEPASSE, benef + gestion, ctx, aff, cle_dedup=f"pret-{aff.pk}-retard-{aujourd_hui}")
            if retard >= params.get("escalade_apres_jours", 3):
                responsables = [b.entite.responsable for b in benef if b.entite and b.entite.responsable]
                if aff.entite.responsable:
                    responsables.append(aff.entite.responsable)
                n += notifier(Evenement.PRET_ESCALADE, responsables + gestion, ctx, aff,
                              cle_dedup=f"pret-{aff.pk}-escalade-{aff.date_retour_prevue}")
    return n


def alertes_mouvements(aujourd_hui):
    from operations.models import Mouvement, Nature
    n = 0
    params, extras = RegleAlerte.config(RegleAlerte.Code.TRANSIT)
    if params is not None:
        limite = timezone.now() - timedelta(days=params.get("jours_max", 5))
        for m in Mouvement.objects.filter(statut=Mouvement.Statut.EN_TRANSIT, date_expedition__lt=limite):
            jours = (timezone.now() - m.date_expedition).days
            dest = destinataires_gestion(m.entite_origine) + extras
            if m.entite_destination:
                dest += destinataires_gestion(m.entite_destination)
            n += notifier(Evenement.TRANSIT_RETARD, dest, {"mouvement": m, "jours": jours, "lien": URL("mouvement_detail", m.pk)},
                          m, cle_dedup=f"transit-{m.pk}-{aujourd_hui.isocalendar()[1]}")
    params, extras = RegleAlerte.config(RegleAlerte.Code.MOUVEMENT_RETOUR)
    if params is not None:
        qs = Mouvement.objects.filter(nature=Nature.PROVISOIRE, date_retour_prevue__isnull=False,
                                      statut__in=[Mouvement.Statut.RECU, Mouvement.Statut.RECU_AVEC_ECART,
                                                  Mouvement.Statut.CLOTURE]).exclude(type=Mouvement.Type.EXTERNE)
        for m in qs:
            if m.retours.exclude(statut__in=[Mouvement.Statut.ANNULE, Mouvement.Statut.REJETE]).exists():
                continue
            jours = (m.date_retour_prevue - aujourd_hui).days
            if jours in params.get("jours_avant", []) or jours < 0:
                dest = destinataires_gestion(m.entite_origine) + destinataires_gestion(m.entite_destination) + extras
                cle = f"mvt-retour-{m.pk}-J{jours}" if jours >= 0 else f"mvt-retour-{m.pk}-retard-{aujourd_hui.isocalendar()[1]}"
                n += notifier(Evenement.MOUVEMENT_RETOUR, dest, {"mouvement": m, "jours": jours,
                                                                 "lien": URL("mouvement_detail", m.pk)}, m, cle_dedup=cle)
    return n


def alertes_licences(aujourd_hui):
    from inventaire.models import Licence
    params, extras = RegleAlerte.config(RegleAlerte.Code.LICENCE)
    if params is None:
        return 0
    n = 0
    for jours in params.get("jours_avant", []):
        for lic in Licence.objects.filter(date_expiration=aujourd_hui + timedelta(days=jours)).select_related("entite", "logiciel"):
            n += notifier(Evenement.LICENCE_EXPIRATION, destinataires_gestion(lic.entite) + extras,
                          {"licence": lic, "jours": jours, "lien": URL("licence_liste")}, lic,
                          cle_dedup=f"licence-{lic.pk}-J{jours}-{lic.date_expiration}")
    return n


def alertes_internet(aujourd_hui):
    """Abonnements internet : rappels avant l'expiration, puis relances tant que le paiement n'est pas saisi."""
    from internet.models import ConnexionInternet
    params, extras = RegleAlerte.config(RegleAlerte.Code.INTERNET)
    if params is None:
        return 0
    n = 0
    rappel = max(int(params.get("rappel_expiree_jours", 2) or 1), 1)
    qs = (ConnexionInternet.objects.filter(statut=ConnexionInternet.Statut.ACTIVE, date_expiration__isnull=False)
          .select_related("entite", "operateur"))
    jours_avant = set(params.get("jours_avant", []))
    for c in qs:
        jours = (c.date_expiration - aujourd_hui).days
        ctx = {"connexion": c, "lien": URL("admin:internet_connexioninternet_change", c.pk)}
        dest = destinataires_gestion(c.entite) + extras
        if jours >= 0 and jours in jours_avant:
            ctx["jours"] = jours
            n += notifier(Evenement.INTERNET_ECHEANCE, dest, ctx, c,
                          cle_dedup=f"internet-{c.pk}-J{jours}-{c.date_expiration}")
        elif jours < 0 and (-jours - 1) % rappel == 0:
            ctx["jours"] = -jours
            n += notifier(Evenement.INTERNET_EXPIREE, dest, ctx, c,
                          cle_dedup=f"internet-{c.pk}-expiree-{c.date_expiration}-{aujourd_hui}")
    return n


def alertes_garanties(aujourd_hui):
    from inventaire.models import Equipement
    params, extras = RegleAlerte.config(RegleAlerte.Code.GARANTIE)
    if params is None:
        return 0
    n = 0
    for jours in params.get("jours_avant", []):
        date = aujourd_hui + timedelta(days=jours)
        qs = (Equipement.objects.filter(fin_garantie=date).exclude(statut=Equipement.Statut.REFORME)
              .select_related("entite", "categorie", "modele"))
        par_entite = {}
        for e in qs:
            par_entite.setdefault(e.entite, []).append(e)
        for entite, equipements in par_entite.items():
            n += notifier(Evenement.GARANTIE_EXPIRATION, destinataires_gestion(entite) + extras,
                          {"equipements": equipements, "jours": jours, "date": date,
                           "lien": URL("equipement_liste") + "?garantie=30"}, entite,
                          cle_dedup=f"garantie-{entite.pk}-{date}-J{jours}")
    return n


def alertes_sla():
    from support.models import Ticket
    from support.services import equipe_support
    params, extras = RegleAlerte.config(RegleAlerte.Code.SLA)
    if params is None:
        return 0
    n = 0
    qs = Ticket.objects.filter(statut__in=Ticket.STATUTS_OUVERTS, date_echeance__lt=timezone.now(),
                               alerte_sla_envoyee=False)
    for t in qs:
        dest = ([t.assigne_a] if t.assigne_a else equipe_support(t)) + list(
            utilisateurs_avec_role([Role.ADMIN_DR], t.entite)) + extras
        n += notifier(Evenement.SLA_DEPASSE, dest, {"ticket": t, "lien": URL("ticket_detail", t.pk)}, t,
                      cle_dedup=f"sla-{t.pk}")
        Ticket.objects.filter(pk=t.pk).update(alerte_sla_envoyee=True)
    return n


def alertes_kb(aujourd_hui):
    from kb.models import KbArticle
    params, extras = RegleAlerte.config(RegleAlerte.Code.KB_REVISION)
    if params is None:
        return 0
    n = 0
    for a in KbArticle.objects.filter(statut=KbArticle.Statut.PUBLIE, date_revision_prevue__lte=aujourd_hui):
        n += notifier(Evenement.KB_REVISION, [a.auteur] + extras if a.auteur else extras,
                      {"article": a, "lien": URL("kb_modifier", a.pk)}, a,
                      cle_dedup=f"kb-{a.pk}-{a.date_revision_prevue}")
    return n


def executer_toutes():
    aujourd_hui = timezone.localdate()
    return {
        "prêts": alertes_prets(aujourd_hui),
        "mouvements": alertes_mouvements(aujourd_hui),
        "licences": alertes_licences(aujourd_hui),
        "garanties": alertes_garanties(aujourd_hui),
        "abonnements internet": alertes_internet(aujourd_hui),
        "SLA": alertes_sla(),
        "base de connaissances": alertes_kb(aujourd_hui),
    }
