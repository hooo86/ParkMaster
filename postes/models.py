"""Administration des postes clients à distance : agents, déploiement de logiciels, supervision, alertes.

Principe : un agent léger installé sur chaque poste (tâche planifiée Windows / timer systemd Linux)
contacte le serveur à intervalle régulier (HTTPS, modèle « pull ») :
  1. il envoie ses mesures (CPU, RAM, disques, services) et, une fois par jour, son inventaire ;
  2. il reçoit en réponse les tâches qui l'attendent (installer, désinstaller, script, redémarrer…) ;
  3. il renvoie le résultat de chaque tâche.
Aucun port n'est ouvert sur les postes : seul le poste initie la connexion.
"""
import hashlib
import secrets
import uuid
from datetime import timedelta

from django.conf import settings
from django.core.files.storage import FileSystemStorage
from django.db import models
from django.utils import timezone

from core.models import Horodate


def _stockage():
    """Stockage privé des installateurs (jamais servi par Nginx : téléchargement via l'API agent)."""
    return FileSystemStorage(location=settings.POSTES_PAQUETS_ROOT)


class SystemeExploitation(models.TextChoices):
    WINDOWS = "WINDOWS", "Windows"
    LINUX = "LINUX", "Linux"


# ---------------------------------------------------------------------------
# Agents
# ---------------------------------------------------------------------------
class Agent(Horodate):
    class Statut(models.TextChoices):
        EN_ATTENTE = "EN_ATTENTE", "En attente d'approbation"
        ACTIF = "ACTIF", "Actif"
        REVOQUE = "REVOQUE", "Révoqué"

    identifiant = models.UUIDField("identifiant", default=uuid.uuid4, unique=True, editable=False)
    jeton_hash = models.CharField(max_length=64, unique=True, editable=False)
    statut = models.CharField("statut", max_length=12, choices=Statut.choices, default=Statut.EN_ATTENTE, db_index=True)
    equipement = models.OneToOneField("inventaire.Equipement", verbose_name="équipement", null=True, blank=True,
                                      on_delete=models.SET_NULL, related_name="agent")
    entite = models.ForeignKey("core.Entite", verbose_name="entité", null=True, blank=True,
                               on_delete=models.SET_NULL, related_name="agents")
    hostname = models.CharField("nom d'hôte", max_length=100, db_index=True)
    numero_serie = models.CharField("n° de série", max_length=100, blank=True, db_index=True)
    os = models.CharField("système", max_length=10, choices=SystemeExploitation.choices)
    os_version = models.CharField("version du système", max_length=200, blank=True)
    version_agent = models.CharField("version de l'agent", max_length=20, blank=True)
    adresse_ip = models.GenericIPAddressField("adresse IP", null=True, blank=True)
    utilisateur_connecte = models.CharField("utilisateur connecté", max_length=150, blank=True)
    dernier_contact = models.DateTimeField("dernier contact", null=True, blank=True, db_index=True)
    date_inventaire = models.DateTimeField("dernier inventaire", null=True, blank=True)
    inventaire = models.JSONField("inventaire matériel", default=dict, blank=True)
    # Dernières mesures (copie du dernier relevé, pour les listes et tableaux de bord)
    cpu = models.FloatField("CPU %", null=True, blank=True)
    ram = models.FloatField("RAM %", null=True, blank=True)
    disque = models.FloatField("disque le plus plein %", null=True, blank=True)
    demarrage = models.DateTimeField("démarré le", null=True, blank=True)
    inventaire_demande = models.BooleanField(default=False, editable=False)
    # Accès distant : le Bureau à distance (RDP) n'est ouvert que sur les postes où il a été demandé ;
    # l'Assistance à distance (prise en main avec accord de l'utilisateur) suit le paramètre global.
    rdp_autorise = models.BooleanField("Bureau à distance (RDP) autorisé", default=False,
                                       help_text="L'agent active le Bureau à distance (avec NLA) sur ce poste")
    acces_distant = models.JSONField("état de l'accès distant", default=dict, blank=True, editable=False,
                                     help_text="Tel que rapporté par l'agent")

    class Meta:
        verbose_name = "poste supervisé"
        verbose_name_plural = "postes supervisés"
        ordering = ["hostname"]

    def __str__(self):
        return self.hostname

    # --- jeton d'authentification (seul son empreinte est stockée) ---------
    @staticmethod
    def empreinte(jeton):
        return hashlib.sha256(jeton.encode()).hexdigest()

    def nouveau_jeton(self):
        jeton = secrets.token_urlsafe(32)
        self.jeton_hash = self.empreinte(jeton)
        return jeton

    @property
    def en_ligne(self):
        if not self.dernier_contact:
            return False
        delai = timedelta(minutes=settings.POSTES_INTERVALLE_MINUTES * 3)
        return timezone.now() - self.dernier_contact <= delai


class Releve(models.Model):
    """Mesures envoyées par l'agent à chaque contact (purgées après POSTES_RETENTION_JOURS)."""
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="releves")
    date = models.DateTimeField(default=timezone.now, db_index=True)
    cpu = models.FloatField("CPU %", null=True, blank=True)
    ram = models.FloatField("RAM %", null=True, blank=True)
    disques = models.JSONField(default=list, blank=True, help_text='[{"volume": "C:", "total_go": 237, "libre_go": 40, "pct": 83}]')
    services = models.JSONField(default=dict, blank=True, help_text='{"Spooler": "Running", ...}')

    class Meta:
        verbose_name = "relevé"
        ordering = ["-date"]
        indexes = [models.Index(fields=["agent", "-date"])]

    def __str__(self):
        return f"{self.agent} {self.date:%d/%m %H:%M}"

    @property
    def disque_max(self):
        pcts = [d.get("pct") for d in self.disques or [] if isinstance(d.get("pct"), (int, float))]
        return max(pcts) if pcts else None


class LogicielDetecte(models.Model):
    """Logiciels trouvés sur le poste lors du dernier inventaire (remplacés à chaque inventaire)."""
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="logiciels_detectes")
    nom = models.CharField(max_length=255)
    editeur = models.CharField(max_length=255, blank=True)
    version = models.CharField(max_length=100, blank=True)

    class Meta:
        verbose_name = "logiciel détecté"
        verbose_name_plural = "logiciels détectés"
        ordering = ["nom"]

    def __str__(self):
        return f"{self.nom} {self.version}"


# ---------------------------------------------------------------------------
# Paquets et déploiements
# ---------------------------------------------------------------------------
class Paquet(Horodate):
    class Methode(models.TextChoices):
        WINGET = "WINGET", "Windows – winget (identifiant)"
        CHOCOLATEY = "CHOCOLATEY", "Windows – Chocolatey (identifiant)"
        MSI = "MSI", "Windows – fichier MSI"
        EXE = "EXE", "Windows – installateur EXE"
        POWERSHELL = "POWERSHELL", "Windows – script PowerShell"
        APT = "APT", "Linux – apt (nom du paquet)"
        DEB = "DEB", "Linux – fichier .deb"
        SHELL = "SHELL", "Linux – script shell"

    OS_PAR_METHODE = {
        Methode.WINGET: SystemeExploitation.WINDOWS, Methode.CHOCOLATEY: SystemeExploitation.WINDOWS,
        Methode.MSI: SystemeExploitation.WINDOWS, Methode.EXE: SystemeExploitation.WINDOWS,
        Methode.POWERSHELL: SystemeExploitation.WINDOWS, Methode.APT: SystemeExploitation.LINUX,
        Methode.DEB: SystemeExploitation.LINUX, Methode.SHELL: SystemeExploitation.LINUX,
    }
    METHODES_FICHIER = {Methode.MSI, Methode.EXE, Methode.DEB}
    METHODES_IDENTIFIANT = {Methode.WINGET, Methode.CHOCOLATEY, Methode.APT}
    METHODES_SCRIPT = {Methode.POWERSHELL, Methode.SHELL}

    nom = models.CharField("nom", max_length=150)
    version = models.CharField("version", max_length=50, blank=True)
    methode = models.CharField("méthode", max_length=12, choices=Methode.choices)
    identifiant = models.CharField("identifiant du paquet", max_length=200, blank=True,
                                   help_text="winget : Mozilla.Firefox · Chocolatey : firefox · apt : firefox")
    fichier = models.FileField("fichier d'installation", upload_to="paquets/%Y/", storage=_stockage, blank=True,
                               help_text="MSI, EXE ou .deb (stocké hors du dossier media public)")
    sha256 = models.CharField("empreinte SHA-256", max_length=64, blank=True, editable=False)
    arguments = models.CharField("arguments d'installation", max_length=500, blank=True,
                                 help_text="ex. /S pour un EXE NSIS ; pour un MSI, ajoutés après /qn /norestart")
    script = models.TextField("script", blank=True,
                              help_text="Script PowerShell (Windows) ou shell (Linux), exécuté en SYSTEM / root")
    commande_desinstallation = models.CharField(
        "commande de désinstallation", max_length=500, blank=True,
        help_text="Facultatif pour winget/Chocolatey/apt/MSI (déduit automatiquement)")
    codes_succes = models.CharField("codes de retour acceptés", max_length=50, default="0,3010",
                                    help_text="3010 = succès, redémarrage requis")
    delai_minutes = models.PositiveIntegerField("délai maximal (minutes)", default=30)
    logiciel = models.ForeignKey("inventaire.Logiciel", verbose_name="logiciel du catalogue", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="paquets",
                                 help_text="Met à jour les installations de l'inventaire après déploiement")
    raccourci_bureau = models.BooleanField(
        "créer un raccourci sur le Bureau", default=False,
        help_text="Windows : raccourci sur le Bureau public (tous les utilisateurs) après installation, "
                  "retiré à la désinstallation")
    raccourci_nom = models.CharField("nom du raccourci", max_length=100, blank=True,
                                     help_text="Par défaut : nom du paquet")
    raccourci_cible = models.CharField(
        "programme du raccourci", max_length=300, blank=True,
        help_text="ex. %ProgramFiles%\\Mailcraft\\Mailcraft.exe — vide : l'agent prend le programme déclaré "
                  "par le logiciel installé (registre Windows)")
    actif = models.BooleanField("actif", default=True)

    class Meta:
        verbose_name = "paquet logiciel"
        verbose_name_plural = "paquets logiciels"
        ordering = ["nom", "-version"]

    def __str__(self):
        return f"{self.nom} {self.version}".strip()

    @property
    def os(self):
        return self.OS_PAR_METHODE.get(self.methode)

    def clean(self):
        from django.core.exceptions import ValidationError
        erreurs = {}
        if self.methode in self.METHODES_FICHIER and not self.fichier:
            erreurs["fichier"] = "Un fichier est requis pour cette méthode."
        if self.methode in self.METHODES_IDENTIFIANT and not self.identifiant:
            erreurs["identifiant"] = "L'identifiant du paquet est requis pour cette méthode."
        if self.methode in self.METHODES_SCRIPT and not self.script.strip():
            erreurs["script"] = "Le script est requis pour cette méthode."
        if self.raccourci_bureau and self.os != SystemeExploitation.WINDOWS:
            erreurs["raccourci_bureau"] = "Le raccourci sur le Bureau n'est proposé que pour les paquets Windows."
        if erreurs:
            raise ValidationError(erreurs)

    def save(self, *args, **kwargs):
        if self.fichier and not getattr(self.fichier, "_committed", True):
            h = hashlib.sha256()
            for bloc in self.fichier.chunks():
                h.update(bloc)
            self.sha256 = h.hexdigest()
        elif not self.fichier:
            self.sha256 = ""
        super().save(*args, **kwargs)

    def codes_acceptes(self):
        return [int(c) for c in self.codes_succes.replace(" ", "").split(",") if c.lstrip("-").isdigit()] or [0]


class Deploiement(Horodate):
    class Action(models.TextChoices):
        INSTALLER = "INSTALLER", "Installer"
        DESINSTALLER = "DESINSTALLER", "Désinstaller"

    nom = models.CharField("nom", max_length=200, blank=True)
    paquet = models.ForeignKey(Paquet, on_delete=models.PROTECT, related_name="deploiements")
    action = models.CharField("action", max_length=12, choices=Action.choices, default=Action.INSTALLER)
    agents = models.ManyToManyField(Agent, verbose_name="postes", blank=True, related_name="deploiements")
    entites = models.ManyToManyField("core.Entite", verbose_name="entités (et sous-entités)", blank=True,
                                     related_name="deploiements_postes",
                                     help_text="Tous les postes actifs de ces entités et de leurs sous-entités")
    date_planifiee = models.DateTimeField("lancer le", null=True, blank=True,
                                          help_text="Vide = immédiatement (au prochain contact des postes)")
    date_lancement = models.DateTimeField("lancé le", null=True, blank=True, editable=False)

    class Meta:
        verbose_name = "déploiement"
        ordering = ["-created_at"]

    def __str__(self):
        return self.nom or f"{self.get_action_display()} {self.paquet}"

    def bilan(self):
        compte = dict(self.taches.values_list("statut").annotate(n=models.Count("id")))
        return {s.label: compte.get(s.value, 0) for s in Tache.Statut if compte.get(s.value)}


class Tache(models.Model):
    class Type(models.TextChoices):
        INSTALLER = "INSTALLER", "Installer un paquet"
        DESINSTALLER = "DESINSTALLER", "Désinstaller un paquet"
        SCRIPT = "SCRIPT", "Exécuter un script"
        INVENTAIRE = "INVENTAIRE", "Inventaire complet"
        REDEMARRER = "REDEMARRER", "Redémarrer"
        MESSAGE = "MESSAGE", "Message à l'utilisateur"

    class Statut(models.TextChoices):
        EN_ATTENTE = "EN_ATTENTE", "En attente"
        ENVOYEE = "ENVOYEE", "Transmise au poste"
        REUSSIE = "REUSSIE", "Réussie"
        ECHEC = "ECHEC", "Échec"
        ANNULEE = "ANNULEE", "Annulée"
        EXPIREE = "EXPIREE", "Expirée"

    STATUTS_OUVERTS = [Statut.EN_ATTENTE, Statut.ENVOYEE]

    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="taches")
    type = models.CharField("type", max_length=12, choices=Type.choices)
    paquet = models.ForeignKey(Paquet, null=True, blank=True, on_delete=models.PROTECT, related_name="taches")
    deploiement = models.ForeignKey(Deploiement, null=True, blank=True, on_delete=models.CASCADE, related_name="taches")
    message = models.CharField("message", max_length=500, blank=True)
    statut = models.CharField("statut", max_length=10, choices=Statut.choices, default=Statut.EN_ATTENTE, db_index=True)
    code_retour = models.IntegerField("code de retour", null=True, blank=True)
    sortie = models.TextField("sortie", blank=True)
    cree_par = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="demandée par", null=True, blank=True,
                                 on_delete=models.SET_NULL, related_name="+")
    date_creation = models.DateTimeField("créée le", default=timezone.now)
    date_envoi = models.DateTimeField("transmise le", null=True, blank=True)
    date_fin = models.DateTimeField("terminée le", null=True, blank=True)

    class Meta:
        verbose_name = "tâche à distance"
        verbose_name_plural = "tâches à distance"
        ordering = ["-date_creation"]

    def __str__(self):
        cible = f" {self.paquet}" if self.paquet else ""
        return f"{self.get_type_display()}{cible} → {self.agent}"


# ---------------------------------------------------------------------------
# Supervision
# ---------------------------------------------------------------------------
class RegleSupervision(models.Model):
    class Metrique(models.TextChoices):
        CPU = "CPU", "Processeur (% utilisé)"
        RAM = "RAM", "Mémoire (% utilisée)"
        DISQUE = "DISQUE", "Disque (% utilisé, volume le plus plein)"
        HORS_LIGNE = "HORS_LIGNE", "Poste sans contact (minutes)"
        SERVICE = "SERVICE", "Service arrêté (nom du service)"

    class Gravite(models.TextChoices):
        AVERTISSEMENT = "AVERTISSEMENT", "Avertissement"
        CRITIQUE = "CRITIQUE", "Critique"

    nom = models.CharField("nom", max_length=150)
    metrique = models.CharField("métrique", max_length=12, choices=Metrique.choices)
    seuil = models.FloatField("seuil", default=90, help_text="% pour CPU/RAM/disque, minutes pour « sans contact »")
    service = models.CharField("nom du service", max_length=150, blank=True,
                               help_text="ex. WinDefend, Spooler (Windows) ou ssh, cron (Linux)")
    occurrences = models.PositiveSmallIntegerField(
        "relevés consécutifs", default=3, help_text="Nombre de relevés successifs au-delà du seuil avant l'alerte")
    os = models.CharField("système", max_length=10, choices=SystemeExploitation.choices, blank=True,
                          help_text="Vide = tous")
    entite = models.ForeignKey("core.Entite", verbose_name="entité (et sous-entités)", null=True, blank=True,
                               on_delete=models.CASCADE, help_text="Vide = tous les postes")
    gravite = models.CharField("gravité", max_length=13, choices=Gravite.choices, default=Gravite.AVERTISSEMENT)
    creer_ticket = models.BooleanField("créer un ticket", default=False)
    emails_supplementaires = models.CharField("destinataires supplémentaires", max_length=500, blank=True,
                                              help_text="Adresses séparées par des virgules")
    actif = models.BooleanField("active", default=True)

    class Meta:
        verbose_name = "règle de supervision"
        verbose_name_plural = "règles de supervision"
        ordering = ["metrique", "nom"]

    def __str__(self):
        return self.nom

    def s_applique_a(self, agent):
        if self.os and self.os != agent.os:
            return False
        if self.entite_id:
            return bool(agent.entite and agent.entite.chemin.startswith(self.entite.chemin))
        return True


class AlerteSupervision(models.Model):
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="alertes")
    regle = models.ForeignKey(RegleSupervision, on_delete=models.CASCADE, related_name="alertes")
    gravite = models.CharField("gravité", max_length=13, choices=RegleSupervision.Gravite.choices)
    message = models.CharField("message", max_length=500)
    valeur = models.FloatField("valeur mesurée", null=True, blank=True)
    date_debut = models.DateTimeField("depuis le", default=timezone.now, db_index=True)
    date_fin = models.DateTimeField("rétablie le", null=True, blank=True)
    acquittee_par = models.ForeignKey(settings.AUTH_USER_MODEL, verbose_name="acquittée par", null=True, blank=True,
                                      on_delete=models.SET_NULL, related_name="+")
    ticket = models.ForeignKey("support.Ticket", null=True, blank=True, on_delete=models.SET_NULL, related_name="+")

    class Meta:
        verbose_name = "alerte de supervision"
        verbose_name_plural = "alertes de supervision"
        ordering = ["date_fin", "-date_debut"]
        constraints = [models.UniqueConstraint(fields=["agent", "regle"], condition=models.Q(date_fin__isnull=True),
                                               name="une_alerte_ouverte_par_regle")]

    def __str__(self):
        return f"{self.agent} – {self.message}"

    @property
    def ouverte(self):
        return self.date_fin is None


class ChangementConfiguration(models.Model):
    """Différence entre deux inventaires successifs d'un poste : matériel (processeur, mémoire, disques, système…)
    ou logiciels (installés, retirés, mis à jour). Reste « à voir » tant qu'un technicien ne l'a pas pris en compte."""
    agent = models.ForeignKey(Agent, on_delete=models.CASCADE, related_name="changements")
    equipement = models.ForeignKey("inventaire.Equipement", null=True, blank=True, on_delete=models.SET_NULL,
                                   related_name="changements_config")
    date = models.DateTimeField("détecté le", default=timezone.now, db_index=True)
    materiel = models.JSONField("matériel", default=list, blank=True,
                                help_text='[{"champ": "Mémoire", "avant": "8 Go", "apres": "16 Go"}]')
    logiciels_ajoutes = models.JSONField("logiciels installés", default=list, blank=True)
    logiciels_retires = models.JSONField("logiciels retirés", default=list, blank=True)
    logiciels_maj = models.JSONField("logiciels mis à jour", default=list, blank=True,
                                     help_text='[{"nom": "Firefox", "avant": "120", "apres": "121"}]')
    vu_le = models.DateTimeField("vu le", null=True, blank=True, db_index=True)
    vu_par = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL,
                               related_name="+")

    class Meta:
        verbose_name = "changement de configuration"
        verbose_name_plural = "changements de configuration"
        ordering = ["-date"]

    def __str__(self):
        return f"{self.agent} – {self.resume()}"

    def resume(self):
        parties = []
        if self.materiel:
            parties.append("matériel : " + ", ".join(m["champ"] for m in self.materiel))
        if self.logiciels_ajoutes:
            parties.append(f"{len(self.logiciels_ajoutes)} logiciel(s) installé(s)")
        if self.logiciels_retires:
            parties.append(f"{len(self.logiciels_retires)} retiré(s)")
        if self.logiciels_maj:
            parties.append(f"{len(self.logiciels_maj)} mis à jour")
        return " · ".join(parties) or "—"
