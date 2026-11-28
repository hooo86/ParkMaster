# Agent ParcInfo – administration des postes à distance

## Côté serveur (une fois)

1. Dans `.env` :
   ```
   POSTES_CLE_ENROLEMENT=<longue chaîne aléatoire>   # python -c "import secrets;print(secrets.token_urlsafe(32))"
   POSTES_APPROBATION_AUTO=False                     # chaque nouveau poste doit être approuvé
   POSTES_X_ACCEL=True                               # production derrière Nginx
   POSTES_PAQUETS_ROOT=/opt/parcinfo/paquets_prives
   ```
2. `python manage.py migrate` (crée les tables et les règles de supervision par défaut).
3. Nginx, dans le `server { }` de ParcInfo :
   ```nginx
   client_max_body_size 2G;               # téléversement des installateurs dans l'admin
   location /paquets-internes/ {
       internal;                          # jamais accessible directement
       alias /opt/parcinfo/paquets_prives/;
   }
   ```
4. Cron (utilisateur parcinfo) :
   ```
   */5 * * * * cd /opt/parcinfo/app && ../venv/bin/python manage.py superviser_postes
   ```
5. Sauvegarder `paquets_prives/` avec `media/`.

## Sur les postes Windows

Les deux fichiers `windows/*.ps1` (sur un partage, ou par GPO de démarrage) :
```powershell
powershell -ExecutionPolicy Bypass -File Installer-Agent.ps1 -Serveur https://parcinfo.entreprise.dz -Cle "<clé>" -Entite DR-EST
```
- Tâche planifiée « ParcInfo Agent » en SYSTEM, toutes les 5 minutes et au démarrage.
- Journal : `C:\ProgramData\ParcInfo\agent.log`. Désinstallation : `Installer-Agent.ps1 -Desinstaller`.
- Relancer le même script sans `-Forcer` met à jour l'agent sans le réenregistrer.

## Sur les postes Linux (systemd, python3)
```sh
sudo sh installer.sh --serveur https://parcinfo.entreprise.dz --cle "<clé>" --entite DR-EST
```
Journal : `journalctl -u parcinfo-agent`. Désinstallation : `sudo sh installer.sh --desinstaller`.

## Utilisation (Administration › Postes clients)

| Besoin | Où |
|---|---|
| Approuver / révoquer un poste, redémarrer, inventaire | Postes supervisés → actions |
| Installer un logiciel | Paquets logiciels (super-admin) puis Postes supervisés → « Installer / désinstaller un logiciel… », ou Déploiements (par entité, planifiable) |
| Suivre le résultat | Déploiement → résultat par poste ; Tâches à distance (sortie complète) |
| Seuils d'alerte | Règles de supervision (CPU, RAM, disque, service arrêté, poste sans contact ; e-mail + ticket optionnel) |
| Alertes en cours | Alertes de supervision (filtre « En cours », action « Acquitter ») |

## Sécurité
- Seul le poste initie la connexion (HTTPS) : aucun port ouvert sur les postes.
- Jeton unique par poste, stocké haché sur le serveur ; un poste révoqué est refusé immédiatement.
- Tout (ré)enregistrement repasse par l'approbation, sauf si `POSTES_APPROBATION_AUTO=True`.
- Les fichiers téléchargés sont vérifiés par SHA-256 avant exécution.
- Paquets, scripts et règles : réservés aux super-administrateurs (ils s'exécutent en SYSTEM/root).
  Les administrateurs d'entité et techniciens déploient les paquets existants dans leur périmètre.
- Toutes les créations et modifications sont dans le journal d'audit.
