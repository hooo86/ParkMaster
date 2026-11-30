"""Modèles d'e-mails par défaut (surchargeables dans l'admin : Notifications › Modèles d'e-mails).

Syntaxe : gabarits Django. Variables communes : app_nom, app_url, lien.
"""

MODELES_PAR_DEFAUT = {
    "TICKET_ACCUSE": (
        "[{{ ticket.numero }}] Votre demande a bien été enregistrée : {{ ticket.titre }}",
        """Bonjour {{ ticket.nom_demandeur }},

Votre demande a été enregistrée sous le numéro {{ ticket.numero }}.
Priorité : {{ ticket.get_priorite_display }}
{% if ticket.date_echeance %}Délai de résolution visé : {{ ticket.date_echeance|date:"d/m/Y H:i" }}{% endif %}

Vous pouvez suivre votre demande ici : {{ lien }}
Pour ajouter une information, répondez simplement à cet e-mail en conservant le numéro [{{ ticket.numero }}] dans l'objet.""",
    ),
    "TICKET_CREE": (
        "[{{ ticket.numero }}] Nouveau ticket ({{ ticket.get_priorite_display }}) : {{ ticket.titre }}",
        """Un nouveau ticket a été créé via {{ ticket.get_canal_display }}.

Demandeur : {{ ticket.nom_demandeur }}
Entité : {{ ticket.entite|default:"—" }}
Catégorie : {{ ticket.categorie|default:"—" }}
Priorité : {{ ticket.get_priorite_display }}

{{ ticket.description|truncatechars:1500 }}

Traiter le ticket : {{ lien }}""",
    ),
    "TICKET_ASSIGNE": (
        "[{{ ticket.numero }}] Ticket assigné : {{ ticket.titre }}",
        """Le ticket {{ ticket.numero }} vous a été assigné.

Demandeur : {{ ticket.nom_demandeur }}
Priorité : {{ ticket.get_priorite_display }} – échéance {{ ticket.date_echeance|date:"d/m/Y H:i"|default:"—" }}

{{ ticket.description|truncatechars:1500 }}

{{ lien }}""",
    ),
    "TICKET_REPONSE": (
        "[{{ ticket.numero }}] Nouvelle réponse : {{ ticket.titre }}",
        """Une nouvelle réponse a été ajoutée au ticket {{ ticket.numero }} par {{ auteur }} :

{{ message }}

Statut actuel : {{ ticket.get_statut_display }}
{{ lien }}

Vous pouvez répondre directement à cet e-mail.""",
    ),
    "TICKET_RESOLU": (
        "[{{ ticket.numero }}] Votre demande est résolue : {{ ticket.titre }}",
        """Bonjour {{ ticket.nom_demandeur }},

Votre demande {{ ticket.numero }} a été marquée comme résolue.
{% if message %}
Solution apportée :
{{ message }}
{% endif %}
Merci de confirmer la résolution et de donner votre avis : {{ lien }}
Si le problème persiste, répondez à cet e-mail : le ticket sera rouvert.""",
    ),
    "SLA_DEPASSE": (
        "[{{ ticket.numero }}] SLA dépassé : {{ ticket.titre }}",
        """Le ticket {{ ticket.numero }} a dépassé son échéance ({{ ticket.date_echeance|date:"d/m/Y H:i" }}).

Priorité : {{ ticket.get_priorite_display }}
Assigné à : {{ ticket.assigne_a|default:"personne" }}
Statut : {{ ticket.get_statut_display }}

{{ lien }}""",
    ),
    "VALIDATION_REQUISE": (
        "[{{ operation.numero }}] Validation requise : {{ libelle_operation }}",
        """Une opération attend votre validation.

{{ libelle_operation }} n° {{ operation.numero }}
Demandeur : {{ operation.demandeur|default:"—" }}
{% if operation.motif %}Motif : {{ operation.motif }}{% endif %}
Étape : {{ etape }}

Valider ou rejeter : {{ lien }}""",
    ),
    "OPERATION_REJETEE": (
        "[{{ operation.numero }}] Opération rejetée",
        """L'opération {{ libelle_operation }} n° {{ operation.numero }} a été rejetée par {{ valideur }}.

Motif : {{ motif|default:"—" }}

{{ lien }}""",
    ),
    "AFFECTATION_ACTIVEE": (
        "[{{ affectation.numero }}] Matériel remis – {{ affectation.get_type_display }}",
        """Bonjour,

Le matériel suivant vous a été remis ({{ affectation.get_type_display|lower }}) :
{% for e in equipements %}- {{ e }}{% if e.numero_serie %} (S/N {{ e.numero_serie }}){% endif %}
{% endfor %}{% if affectation.date_retour_prevue %}
Date de retour prévue : {{ affectation.date_retour_prevue|date:"d/m/Y" }}{% endif %}

La décharge est jointe à ce message.
{{ lien }}""",
    ),
    "PRET_ECHEANCE": (
        "[{{ affectation.numero }}] Rappel : retour du matériel prêté dans {{ jours }} jour(s)",
        """Bonjour,

Le matériel qui vous a été prêté doit être restitué le {{ affectation.date_retour_prevue|date:"d/m/Y" }} :
{% for e in equipements %}- {{ e }}
{% endfor %}
Si vous avez besoin d'une prolongation, contactez le service informatique.
{{ lien }}""",
    ),
    "PRET_DEPASSE": (
        "[{{ affectation.numero }}] RETARD : matériel prêté à restituer",
        """Bonjour,

La date de retour du matériel prêté ({{ affectation.date_retour_prevue|date:"d/m/Y" }}) est dépassée de {{ jours }} jour(s) :
{% for e in equipements %}- {{ e }}
{% endfor %}
Merci de le restituer au plus vite au service informatique.
{{ lien }}""",
    ),
    "PRET_ESCALADE": (
        "[{{ affectation.numero }}] Escalade : prêt non restitué depuis {{ jours }} jour(s)",
        """Le matériel prêté à {{ beneficiaires }} n'a pas été restitué.
Retour prévu le {{ affectation.date_retour_prevue|date:"d/m/Y" }} (retard : {{ jours }} jour(s)).
{% for e in equipements %}- {{ e }}
{% endfor %}
{{ lien }}""",
    ),
    "MOUVEMENT_EXPEDIE": (
        "[{{ mouvement.numero }}] Matériel expédié vers {{ mouvement.destination_libelle }}",
        """Le mouvement {{ mouvement.numero }} a été expédié.

Origine : {{ mouvement.entite_origine }}
Destination : {{ mouvement.destination_libelle }}
Nature : {{ mouvement.get_nature_display }}{% if mouvement.date_retour_prevue %} (retour prévu le {{ mouvement.date_retour_prevue|date:"d/m/Y" }}){% endif %}
Transporteur : {{ mouvement.transporteur|default:"—" }}

Matériel :
{% for l in lignes %}- {{ l.equipement }}
{% endfor %}
Merci de confirmer la réception dans l'application : {{ lien }}""",
    ),
    "MOUVEMENT_RECU": (
        "[{{ mouvement.numero }}] Réception confirmée{% if ecarts %} AVEC ÉCARTS{% endif %}",
        """La réception du mouvement {{ mouvement.numero }} a été confirmée par {{ mouvement.receptionnaire }}.
Statut : {{ mouvement.get_statut_display }}
{% if ecarts %}
Écarts constatés :
{% for l in ecarts %}- {{ l.equipement }} : {{ l.get_resultat_reception_display }} {{ l.observation }}
{% endfor %}{% endif %}
{{ lien }}""",
    ),
    "MOUVEMENT_ECART": (
        "[{{ mouvement.numero }}] Écart à la réception",
        """Des écarts ont été constatés à la réception du mouvement {{ mouvement.numero }} :
{% for l in ecarts %}- {{ l.equipement }} : {{ l.get_resultat_reception_display }} {{ l.observation }}
{% endfor %}
Un ticket de litige a été ouvert pour chaque écart.
{{ lien }}""",
    ),
    "TRANSIT_RETARD": (
        "[{{ mouvement.numero }}] Matériel en transit depuis {{ jours }} jours",
        """Le mouvement {{ mouvement.numero }} ({{ mouvement.entite_origine }} → {{ mouvement.destination_libelle }})
a été expédié le {{ mouvement.date_expedition|date:"d/m/Y" }} et n'a toujours pas été réceptionné.

{{ lien }}""",
    ),
    "MOUVEMENT_RETOUR": (
        "[{{ mouvement.numero }}] Retour du matériel {% if jours < 0 %}en retard{% else %}prévu dans {{ jours }} jour(s){% endif %}",
        """Le mouvement provisoire {{ mouvement.numero }} ({{ mouvement.entite_origine }} → {{ mouvement.destination_libelle }})
prévoit un retour du matériel le {{ mouvement.date_retour_prevue|date:"d/m/Y" }}.

Créez le mouvement de retour depuis l'application : {{ lien }}""",
    ),
    "LICENCE_EXPIRATION": (
        "Licence {{ licence }} : expiration dans {{ jours }} jour(s)",
        """La licence suivante arrive à expiration :

Logiciel : {{ licence.logiciel }}
Libellé : {{ licence.libelle|default:"—" }}
Entité : {{ licence.entite }}
Expiration : {{ licence.date_expiration|date:"d/m/Y" }}
Postes : {{ licence.nb_utilises }} utilisés / {{ licence.nb_postes }}

{{ lien }}""",
    ),
    "INTERNET_ECHEANCE": (
        "Internet {{ connexion }} : abonnement {% if jours == 0 %}expire aujourd'hui{% else %}expire dans {{ jours }} jour(s){% endif %}",
        """L'abonnement de la connexion internet suivante arrive à expiration. Pensez à le payer pour éviter la coupure.

Connexion : {{ connexion }}
Opérateur : {{ connexion.operateur|default:"—" }}
Entité : {{ connexion.entite }}
Téléphone : {{ connexion.numero_telephone|default:"—" }}
N° de contrat : {{ connexion.numero_contrat|default:"—" }}
Adresse IP : {{ connexion.adresse_ip|default:"—" }}
Payé jusqu'au : {{ connexion.date_expiration|date:"d/m/Y" }}
Montant à payer : {% if connexion.cout %}{{ connexion.cout|floatformat:2 }} DA ({{ connexion.get_periodicite_display|lower }}){% else %}non renseigné{% endif %}

Enregistrer le paiement : {{ lien }}""",
    ),
    "INTERNET_EXPIREE": (
        "Internet {{ connexion }} : abonnement expiré depuis {{ jours }} jour(s)",
        """L'abonnement de la connexion internet suivante est expiré et aucun paiement n'a été enregistré.

Connexion : {{ connexion }}
Opérateur : {{ connexion.operateur|default:"—" }}
Entité : {{ connexion.entite }}
Téléphone : {{ connexion.numero_telephone|default:"—" }}
N° de contrat : {{ connexion.numero_contrat|default:"—" }}
Expiré le : {{ connexion.date_expiration|date:"d/m/Y" }}
Montant à payer : {% if connexion.cout %}{{ connexion.cout|floatformat:2 }} DA{% else %}non renseigné{% endif %}

Si le paiement a déjà été fait, enregistrez-le sur la fiche de la connexion : {{ lien }}
Si la connexion n'est plus utilisée, passez-la au statut « Résiliée » pour arrêter ces rappels.""",
    ),
    "GARANTIE_EXPIRATION": (
        "{{ equipements|length }} équipement(s) : fin de garantie dans {{ jours }} jour(s)",
        """Les équipements suivants arrivent en fin de garantie le {{ date|date:"d/m/Y" }} :
{% for e in equipements %}- {{ e }} – {{ e.entite.nom }}{% if e.numero_serie %} (S/N {{ e.numero_serie }}){% endif %}
{% endfor %}
{{ lien }}""",
    ),
    "EQUIPEMENT_PANNE": (
        "Équipement en panne : {{ equipement }}",
        """L'équipement {{ equipement }} ({{ equipement.entite }}) est passé au statut « En panne ».
{% if motif %}Motif : {{ motif }}{% endif %}

{{ lien }}""",
    ),
    "DEPART_UTILISATEUR": (
        "Départ de {{ utilisateur }} : matériel à récupérer",
        """Le compte Active Directory de {{ utilisateur }} ({{ utilisateur.username }}) a été désactivé,
mais du matériel lui est encore affecté :
{% for a in affectations %}- {{ a.numero }} : {% for l in a.lignes.all %}{% if l.actif %}{{ l.equipement }}; {% endif %}{% endfor %}
{% endfor %}
Pensez à organiser la restitution : {{ lien }}""",
    ),
    "KB_REVISION": (
        "Base de connaissances : article à réviser – {{ article.titre }}",
        """L'article « {{ article.titre }} » devait être révisé le {{ article.date_revision_prevue|date:"d/m/Y" }}.

{{ lien }}""",
    ),
    "POSTE_ALERTE": (
        "[Supervision{% if alerte.gravite == 'CRITIQUE' %} – CRITIQUE{% endif %}] {{ alerte.message }}",
        """Une alerte de supervision vient de s'ouvrir.

Poste : {{ agent.hostname }}{% if agent.equipement %} ({{ agent.equipement }}){% endif %}
Entité : {{ agent.entite|default:"—" }}
Système : {{ agent.get_os_display }} {{ agent.os_version }}
Utilisateur connecté : {{ agent.utilisateur_connecte|default:"—" }}
Règle : {{ alerte.regle }} – gravité {{ alerte.get_gravite_display }}
Depuis : {{ alerte.date_debut|date:"d/m/Y H:i" }}
{% if alerte.ticket %}Ticket créé : {{ alerte.ticket.numero }}{% endif %}

{{ lien }}""",
    ),
    "POSTE_RETABLI": (
        "[Supervision] Rétabli : {{ alerte.message }}",
        """L'alerte « {{ alerte.message }} » est terminée.

Poste : {{ agent.hostname }}
Durée : du {{ alerte.date_debut|date:"d/m/Y H:i" }} au {{ alerte.date_fin|date:"d/m/Y H:i" }}

{{ lien }}""",
    ),
}
