# ParcMaster — document de passation

Ce document permet de reprendre le projet depuis un autre compte, par une autre personne ou une nouvelle
conversation avec un assistant. Il résume l'application, son installation, l'état actuel et la façon de travailler.

> **Confidentialité.** Le dépôt contient des noms internes : domaine, adresse de la VM, noms de postes d'exemple.
> Gardez-le **privé**. Aucun secret n'y figure : mots de passe, clés et `.env` restent sur le serveur.
> Ne les copiez jamais dans une conversation, un ticket ou un commit.

---

## 1. En bref

| | |
|---|---|
| **Application** | ParcMaster : gestion du parc informatique du LNHC (Algérie) |
| **Code** | dépôt GitHub `hooo86/ParkMaster`, branche `main` |
| **Technique** | Python 3.12, Django 5.2, PostgreSQL 16 (production), SQLite (développement) |
| **Production** | VM Ubuntu `192.168.8.41`, Gunicorn (socket unix) + Nginx, **https://parkmaster.lnhc.dz:8443** |
| **Pourquoi le port 8443** | les ports 80/443 de la VM appartiennent au proxy Docker d'une autre application (CarboRewind) |
| **Certificat** | autorité de certification interne « ParcInfo » (`/etc/parcinfo-tls/`), à importer sur les postes clients |
| **Langue** | interface, code, commentaires et messages de commit en **français** |
| **Tests** | 130 tests automatiques (`python manage.py test`), tous verts au dernier commit |

---

## 2. Fonctionnalités

### Inventaire (`inventaire`, `gestion`)
- Équipements :
  - catégories, familles, marques, modèles, entités, emplacements, fournisseurs ;
  - garantie, valeur, observations, rattachement d'un équipement à un autre (écran → poste).
- Configuration matérielle des ordinateurs, dans `Equipement.caracteristiques` :
  - processeur, mémoire, OS, carte graphique, écran ;
  - **architecture** en liste (64 bits / 32 bits / ARM64) ;
  - **plusieurs disques** avec leur type (SSD, NVMe, HDD, eMMC) : clé `Disques` = liste détaillée, `Disque` et `Type de disque` = résumés texte.
- **Nom d'hôte** (nom usuel / GLPI) et **nom NetBIOS** (nom réseau remonté par l'agent) : deux champs distincts, tous deux conservés.
- Liste :
  - colonnes au choix, tri, sélection multiple et actions par lot, export CSV ;
  - **recherche sur tous les champs** (tous les mots doivent être trouvés, « expression » entre guillemets) ;
  - panneau **« Plus de filtres »** (un critère par champ).
- **Alertes** (icône ⚠ dans la liste et sur la fiche, widget récapitulatif) :
  - changement de configuration matérielle ou logicielle détecté par l'agent ;
  - prêt non rendu à la date prévue.
- Historique de toutes les modifications (journal d'audit) et historique des affectations.

### Opérations (`operations`)
- **Affectations** :
  - définitive ou **provisoire** (prêt), avec date de retour obligatoire et rappels / escalade en cas de retard ;
  - affectation rapide depuis la fiche, décharge PDF.
- Règle métier : un équipement ne s'affecte qu'à un utilisateur de **son entité**. Sinon, il faut d'abord un **transfert**.
- **Transfert** par assistant (date, motif, entité de destination, prochain bénéficiaire, état). L'affectation se fait automatiquement à la réception.
- Mouvements : création → soumission → validation → expédition → réception.

### Support, base de connaissances, notifications (`support`, `kb`, `notifications`)
- Tickets avec SLA, base de connaissances.
- Notifications et alertes quotidiennes : prêts, garanties, licences, SLA.

### Connexions internet (`internet`)
- Fiche par ligne : opérateur (fournisseur), type (fibre, ADSL, 4G, LS, VSAT…), statut, entité, emplacement,
  **numéro de téléphone**, n° de contrat, **adresse IP** (fixe ou non), masque, passerelle, DNS, débit,
  identifiant et **mot de passe chiffré**, modem / routeur rattaché.
- **Coût** de l'abonnement et périodicité (mensuelle à annuelle), coût mensuel / annuel calculé.
- **Paiements** saisis sur la fiche (ou action de lot « paiement de la période suivante ») :
  montant et période remplis par défaut, justificatif joint ; chaque paiement **prolonge la date d'expiration**,
  l'annulation du dernier paiement la ramène en arrière.
- Liste : filtre par échéance (expirées, ≤ 7 j, ≤ 30 j), total des coûts, export CSV. Pastille dans le menu
  « Internet » (expirées ou ≤ 7 j) et rappel sur le tableau de bord.
- **Alertes e-mail** (règle `INTERNET`, réglable dans Notifications › Règles d'alerte) : à J-15, 7, 3, 1 et le jour même,
  puis relance tous les 2 jours tant que l'abonnement expiré n'est pas payé (sauf connexion suspendue ou résiliée).
- Droits : admin d'entité (tout), gestionnaire de stock (saisie), technicien et valideur (lecture).

### Comptes et organisation (`comptes`, `core`)
- Rôles : super-admin, admin d'entité (`ADMIN_DR`), technicien, gestionnaire de stock, valideur, utilisateur. Des groupes standard sont synchronisés avec ces rôles.
- Arborescence des entités : DG → DR → unités / antennes. Périmètre de visibilité par entité.
- **Active Directory** (`ldap3`) :
  - import des utilisateurs, chaque OU étant rattachée à l'entité de même nom ;
  - connexion avec le mot de passe AD pour les comptes liés ;
  - synchronisation horaire.
- Suppression d'un utilisateur : ses affectations sont clôturées et le matériel est conservé ; on peut aussi tout réaffecter à un autre utilisateur.

### Import GLPI (`glpi`)
- Import par API, par base MySQL (`pymysql`) ou par dump SQL phpMyAdmin.
- Rapprochement des entités GLPI avec l'arborescence existante.
- Configuration matérielle importée (processeur, mémoire, disques, OS, architecture, carte graphique).
- Option `--configuration-seule` : met à jour uniquement la configuration des équipements déjà importés.

### Postes clients / administration à distance (`postes`)
- **Agent Windows** (`agent/windows/ParcInfoAgent.ps1`, version **1.2.0**) et agent Linux (`agent/linux/parcinfo-agent.py`, 1.0.0).
- Fonctionnement de l'agent :
  - tâche planifiée en SYSTEM, contact du serveur toutes les 5 minutes (modèle « pull » en HTTPS) ;
  - authentification par jeton (`Authorization: Agent …`).
- Installation de l'agent : page « Installer l'agent ». Elle fournit un paquet préconfiguré avec la clé d'enrôlement et le certificat.
- **Approbation** des nouveaux postes (bouton sur la fiche, à la fusion, rappel dans la liste), réservée aux super-admins et admins d'entité.
- **Rattachement** poste ↔ équipement :
  - automatique, par n° de série, MAC, nom NetBIOS ou nom d'hôte, quand la correspondance est unique ;
  - sinon par **fusion**, avec une comparaison champ par champ.
- Inventaire et mesures :
  - mesures CPU / RAM / disques, règles de supervision et alertes ;
  - inventaire matériel et logiciel quotidien, ou à la demande avec le bouton **Actualiser** ;
  - **détection des changements** de configuration (modèle `ChangementConfiguration`). Les simples mises à jour de version sont historisées sans alerte.
- **Déploiements** :
  - paquets winget, Chocolatey, MSI, EXE, PowerShell, apt, .deb ;
  - option de raccourci sur le Bureau public ;
  - statut global et avancement par poste, relance, annulation ;
  - explication des codes MSI (par exemple 1633 = mauvaise architecture).
- **Accès distant** (outils Windows natifs) :
  - « Prendre la main » : Assistance à distance, `msra /offerRA`, avec l'accord de l'utilisateur ;
  - « Bureau à distance » : RDP avec NLA, activé seulement à la demande, poste par poste ;
  - **lanceur** `Installer-Lanceur-ParcMaster.cmd`, qui installe le protocole `parcmaster://` sur le PC du technicien ;
  - chaque accès est inscrit au journal d'audit.
- **Mise à jour automatique** de l'agent :
  - à partir de la version 1.1.0, l'agent télécharge lui-même la nouvelle version et vérifie son empreinte SHA-256 ;
  - les agents 1.0.0 reçoivent une tâche de mise à jour.

### Interface
- Design « Stitch » : barre latérale et en-tête communs (`templates/partials/`), `static/css/parcmaster*.css`.
- L'administration Django est habillée de la même manière (`templates/admin/base.html`).
- Listes déroulantes de plus de 8 éléments : 8 lignes visibles, filtre dès la première lettre (`static/js/listes.js`).
- Double-clic sur une ligne de liste pour ouvrir la fiche (`static/js/lignes.js`).

---

## 3. Organisation du code

```
parcinfo/        réglages Django (settings.py lit les variables du .env), urls, wsgi
core/            entités, emplacements, paramètres (chiffrés), audit, permissions, admin principal
comptes/         utilisateurs, rôles, groupes, Active Directory (ad.py, backends.py)
inventaire/      équipements, modèles, logiciels, licences ; configuration.py, formulaires.py
operations/      affectations, transferts, mouvements, achats ; services.py = règles métier
support/ kb/     tickets, base de connaissances
notifications/   notifications et alertes planifiées (alertes.py)
postes/          agents : api.py, services.py, fusion.py, acces.py, admin.py, telechargement.py
gestion/         interface ParcMaster (tableau de bord, inventaire, fiches) ; recherche_equipements.py
glpi/            import GLPI (importeur.py, client_*.py)
internet/        connexions internet, paiements des abonnements (alertes : notifications/alertes.py)
agent/           agents Windows / Linux
deploy/          deploy.sh (installation et mise à jour), nginx-parcinfo.conf, parcinfo.service
templates/ static/
```

Les règles métier sont dans les `services.py`, pas dans les vues. Chaque fonctionnalité a ses tests à côté du code (`tests*.py`).

---

## 4. Travailler sur le projet

### Développement local (Windows)
```powershell
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.exemple .env        # puis adapter : DB_ENGINE=sqlite, DEBUG, etc.
.venv\Scripts\python manage.py migrate
.venv\Scripts\python manage.py createsuperuser
.venv\Scripts\python manage.py runserver
```
- Tests : `.venv\Scripts\python manage.py test`
- Une autre base SQLite peut être utilisée avec la variable `SQLITE_PATH`, par exemple une copie de démonstration.

### Mise en production
La procédure est la même à chaque fois :
1. Créer l'archive du code, **sans** `.git`, `.venv`, `.env`, `db.sqlite3`, `media`, `staticfiles`, `paquets_prives`, `imports_prives` ni `__pycache__` :
   ```bash
   tar --exclude=./.git --exclude=./.venv --exclude=./.claude --exclude=./db.sqlite3 --exclude=./media \
       --exclude=./.env --exclude='__pycache__' --exclude=./staticfiles --exclude=./paquets_prives \
       --exclude=./imports_prives -czf parcinfo.tar.gz .
   ```
2. La copier sur la VM avec `deploy/deploy.sh` :
   `scp parcinfo.tar.gz deploy/deploy.sh <compte>@192.168.8.41:/tmp/`
3. **La personne qui a les droits sudo** lance :
   `ssh -t <compte>@192.168.8.41 "sudo bash /tmp/deploy.sh /tmp/parcinfo.tar.gz"`

`deploy.sh` est idempotent. Il installe le code, puis lance pip, `migrate`, `collectstatic`, redémarre Gunicorn, recharge Nginx et met en place les tâches cron. Il ne remplace jamais le `.env` existant.

### Vérifier la production sans droits sudo
- Service : `systemctl is-active parcinfo` et `journalctl -u parcinfo` (erreurs 500 avec leur trace).
- Nginx : `/var/log/nginx/parcinfo.access.log` et `parcinfo.error.log`, lisibles par le groupe `adm`.
  - Les agents apparaissent sur `/api/postes/rapport/` toutes les 5 minutes.
- Le `.env` et les fichiers de l'application ne sont lisibles que par l'utilisateur système `parcinfo`.

### Pièges connus
- **SQLite ≠ PostgreSQL** :
  - PostgreSQL refuse le caractère nul (`\x00`) et `SELECT … FOR UPDATE` sur une jointure externe. Utiliser `select_for_update(of=("self",))`.
  - Certains bugs n'apparaissent donc qu'en production : regarder `journalctl -u parcinfo`.
- **Cache des fichiers statiques** : `STATIC_VERSION` est calculé à partir des dates de modification de `static/css` et `static/js`. Après un déploiement, les utilisateurs doivent faire **Ctrl + F5**.
- **Scripts PowerShell de l'agent** : toujours vérifier la syntaxe avec `[System.Management.Automation.Language.Parser]::ParseFile`. Ne pas écrire de `\` dans des heredocs bash : les fichiers se modifient plus sûrement avec un éditeur.
- **Montée de version de l'agent** : modifier `$VERSION` dans `ParcInfoAgent.ps1`. Le serveur lit cette version et diffuse la mise à jour tout seul.
- **Formulaire équipement** : les champs de configuration sont déclarés sur la classe via `type()` (`inventaire/formulaires.py`). C'est nécessaire pour l'administration.

---

## 5. État actuel et suites possibles

**En production** (dernier déploiement le 29/11/2026, commit `7ced4d6`) :
- tout ce qui est décrit au § 2 ;
- le poste DG-0058 (192.168.3.19) est supervisé, et son agent est passé seul en 1.2.0 ;
- un second poste (192.168.3.15) envoie ses rapports : probablement **en attente d'approbation**, à approuver ou à fusionner avec sa fiche.

**Points ouverts / idées** :
- **Assistance à distance depuis un PC hors domaine** :
  - `msra` s'authentifie avec le compte Windows du technicien ;
  - depuis un PC hors domaine, il faut `runas /netonly /user:LNHC\<compte> "msra.exe /offerRA <poste>"`, ou un PC de technicien joint au domaine ;
  - piste : intégrer `runas /netonly` au lanceur.
- **Sessions Bureau à distance** : l'agent ne voit que la session console. Détecter aussi les sessions RDP (`quser`).
- **Agent Linux** : toujours en 1.0.0, sans mise à jour automatique ni détection du type de disque.
- **Active Directory** : le compte de service est à saisir dans Organisation › Active Directory, puis Tester / Aperçu avant la synchronisation.
- **E-mails entrants** : `IMAP_HOST` n'est pas configuré. La tâche cron `relever_emails` échoue sans conséquence tant qu'il ne l'est pas.

---

## 6. Reprendre avec un assistant (nouvelle conversation)

1. Donner accès au dépôt (cloner `hooo86/ParkMaster`) et ouvrir le dossier du projet.
2. Commencer la conversation par : *« Lis `docs/PASSATION.md` puis continue le projet ParcMaster. »*
3. Rappeler les conventions :
   - réponses et code **en français** ;
   - chaque changement est accompagné de tests et vérifié dans le navigateur ;
   - un commit par fonctionnalité, poussé sur `main` ;
   - livraison sur la VM par archive + `deploy.sh`, lancé par la personne qui a les droits sudo.
4. Règles de sécurité à garder :
   - ne jamais transmettre de mot de passe, de clé ni le `.env` dans la conversation ;
   - les comptes de service (AD, GLPI) se saisissent dans l'interface ;
   - supprimer les dumps (GLPI…) après usage, car ils contiennent des comptes.
