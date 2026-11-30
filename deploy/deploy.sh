#!/bin/bash
# Installation / mise à jour de ParcInfo sur Ubuntu, à côté d'autres applications.
# Usage (root) : bash deploy.sh /tmp/parcinfo.tar.gz
# Variables : DOMAINE (parkmaster.lnhc.dz), PORT (8443), IP (première IP de la VM).
# Idempotent : relancer le script avec une nouvelle archive met l'application à jour.
set -euo pipefail
ARCHIVE="${1:?archive du code attendue}"
DOMAINE="${DOMAINE:-parkmaster.lnhc.dz}"
PORT="${PORT:-8443}"
IP="${IP:-$(hostname -I | awk '{print $1}')}"
URL="https://$DOMAINE:$PORT"
BASE=/opt/parcinfo; APP=$BASE/app; VENV=$BASE/venv; T=/etc/parcinfo-tls
[ "$(id -u)" -eq 0 ] || { echo "À lancer en root (sudo)." >&2; exit 1; }

echo "== 1. Paquets système"
apt-get update -q
if ! command -v nginx >/dev/null; then
    # Nginx ne doit pas démarrer avec son site par défaut : le port 80 appartient à une autre application
    printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d; chmod +x /usr/sbin/policy-rc.d
    trap 'rm -f /usr/sbin/policy-rc.d' EXIT
    DEBIAN_FRONTEND=noninteractive apt-get install -y -q nginx
    rm -f /etc/nginx/sites-enabled/default /usr/sbin/policy-rc.d
fi
DEBIAN_FRONTEND=noninteractive apt-get install -y -q python3 python3-venv python3-dev build-essential \
    libpq-dev postgresql rsync openssl

echo "== 2. Utilisateur système"
id parcinfo >/dev/null 2>&1 || useradd --system --home-dir $BASE --shell /usr/sbin/nologin parcinfo
install -d -o parcinfo -g www-data -m 750 $BASE $APP $BASE/paquets_prives
install -d -o parcinfo -g parcinfo -m 750 $BASE/sauvegardes

echo "== 3. Code"
TMP=$(mktemp -d); tar -xzf "$ARCHIVE" -C "$TMP"
rsync -a --delete --exclude .env --exclude media/ --exclude staticfiles/ --exclude db.sqlite3 \
    --exclude .venv/ --exclude paquets_prives/ --exclude imports_prives/ --exclude __pycache__/ "$TMP"/ $APP/
rm -rf "$TMP"
install -d -o parcinfo -g www-data -m 750 $APP/media
chown -R parcinfo:www-data $APP
# Nginx (groupe www-data) doit pouvoir traverser le dossier pour servir les fichiers statiques,
# quel que soit le mode du dossier racine de l'archive (mktemp -d crée un dossier en 700).
chmod 750 $APP

echo "== 4. Configuration et base PostgreSQL dédiée"
if [ ! -f $APP/.env ]; then
    gen() { python3 -c "import secrets;print(secrets.token_urlsafe($1))"; }
    DBPASS=$(gen 24)
    FKEY=$(python3 -c 'import base64,os;print(base64.urlsafe_b64encode(os.urandom(32)).decode())')
    sed -e "s|^DJANGO_SECRET_KEY=.*|DJANGO_SECRET_KEY=$(gen 50)|" \
        -e "s|^FIELD_ENCRYPTION_KEY=.*|FIELD_ENCRYPTION_KEY=$FKEY|" \
        -e "s|^DB_PASSWORD=.*|DB_PASSWORD=$DBPASS|" \
        -e "s|^POSTES_CLE_ENROLEMENT=.*|POSTES_CLE_ENROLEMENT=$(gen 32)|" \
        -e "s|^DJANGO_ALLOWED_HOSTS=.*|DJANGO_ALLOWED_HOSTS=$DOMAINE,$IP|" \
        -e "s|^DJANGO_CSRF_TRUSTED_ORIGINS=.*|DJANGO_CSRF_TRUSTED_ORIGINS=$URL,https://$IP:$PORT|" \
        -e "s|^APP_URL=.*|APP_URL=$URL|" \
        -e "s|parkmaster.lnhc.dz|$DOMAINE|g" \
        $APP/.env.exemple > $APP/.env
    chown parcinfo:parcinfo $APP/.env; chmod 600 $APP/.env
    if sudo -u postgres psql -tAc "SELECT 1 FROM pg_roles WHERE rolname='parcinfo'" | grep -q 1; then
        sudo -u postgres psql -q -c "ALTER ROLE parcinfo PASSWORD '$DBPASS'"
    else
        sudo -u postgres psql -q -c "CREATE ROLE parcinfo LOGIN PASSWORD '$DBPASS'"
    fi
    sudo -u postgres psql -tAc "SELECT 1 FROM pg_database WHERE datname='parcinfo'" | grep -q 1 || \
        sudo -u postgres createdb -O parcinfo -E UTF8 parcinfo
    echo "   $APP/.env créé avec des secrets générés"
fi

echo "== 5. Environnement Python"
[ -x $VENV/bin/python ] || sudo -u parcinfo python3 -m venv $VENV
sudo -u parcinfo $VENV/bin/pip install -q --upgrade pip
sudo -u parcinfo $VENV/bin/pip install -q -r $APP/requirements.txt

echo "== 6. Migrations et fichiers statiques"
cd $APP
sudo -u parcinfo $VENV/bin/python manage.py migrate --noinput
sudo -u parcinfo $VENV/bin/python manage.py collectstatic --noinput -v 0

echo "== 7. Service Gunicorn"
install -m 644 $APP/deploy/parcinfo.service /etc/systemd/system/parcinfo.service
systemctl daemon-reload
systemctl enable parcinfo >/dev/null 2>&1
systemctl restart parcinfo

echo "== 8. Certificat (autorité locale ParcInfo)"
install -d -m 755 $T
if [ ! -f $T/ca.key ]; then
    openssl req -x509 -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -days 3650 \
        -subj "/CN=ParcInfo - autorite locale" -keyout $T/ca.key -out $T/ca.crt 2>/dev/null
    chmod 600 $T/ca.key; chmod 644 $T/ca.crt
fi
if [ ! -f $T/server.crt ] || ! openssl x509 -in $T/server.crt -noout -ext subjectAltName | grep -q "DNS:$DOMAINE"; then
    printf 'subjectAltName=DNS:%s,IP:%s\nextendedKeyUsage=serverAuth\nbasicConstraints=CA:FALSE\n' "$DOMAINE" "$IP" > $T/ext.cnf
    openssl req -newkey ec -pkeyopt ec_paramgen_curve:P-256 -nodes -subj "/CN=$DOMAINE" \
        -keyout $T/server.key -out $T/server.csr 2>/dev/null
    openssl x509 -req -in $T/server.csr -CA $T/ca.crt -CAkey $T/ca.key -CAcreateserial -days 825 -sha256 \
        -extfile $T/ext.cnf -out $T/server.crt 2>/dev/null
    chmod 600 $T/server.key; rm -f $T/server.csr
fi

echo "== 9. Nginx (site dédié sur le port $PORT, rechargement sans coupure)"
sed -e "s|parkmaster.lnhc.dz|$DOMAINE|g" -e "s|8443|$PORT|g" $APP/deploy/nginx-parcinfo.conf \
    > /etc/nginx/sites-available/parcinfo
ln -sf /etc/nginx/sites-available/parcinfo /etc/nginx/sites-enabled/parcinfo
nginx -t
systemctl enable nginx >/dev/null 2>&1
if systemctl is-active --quiet nginx; then systemctl reload nginx; else systemctl start nginx; fi

echo "== 10. Tâches planifiées"
cat > /etc/cron.d/parcinfo <<CRON
SHELL=/bin/bash
*/5 * * * * parcinfo cd $APP && $VENV/bin/python manage.py relever_emails >> /var/log/parcinfo-cron.log 2>&1
*/5 * * * * parcinfo cd $APP && $VENV/bin/python manage.py superviser_postes >> /var/log/parcinfo-cron.log 2>&1
0 7 * * *   parcinfo cd $APP && $VENV/bin/python manage.py envoyer_alertes >> /var/log/parcinfo-cron.log 2>&1
0 * * * *   parcinfo cd $APP && $VENV/bin/python manage.py synchro_ad >> /var/log/parcinfo-cron.log 2>&1
30 2 * * *  parcinfo pg_dump parcinfo | gzip > $BASE/sauvegardes/parcinfo-\$(date +\%u).sql.gz
CRON
touch /var/log/parcinfo-cron.log; chown parcinfo /var/log/parcinfo-cron.log

echo "== Terminé"
systemctl is-active parcinfo nginx
curl -s -o /dev/null --cacert $T/ca.crt --resolve "$DOMAINE:$PORT:127.0.0.1" \
    -w "   $URL/admin/login/ -> HTTP %{http_code}\n" "$URL/admin/login/"
