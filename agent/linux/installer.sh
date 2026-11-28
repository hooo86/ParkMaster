#!/bin/sh
# Installe l'agent ParcInfo sur un poste Linux (systemd).
#   sudo sh installer.sh --serveur https://parcinfo.entreprise.dz --cle XXXX [--entite DR-EST] [--intervalle 5]
#   sudo sh installer.sh --desinstaller
set -eu
INTERVALLE=5
[ "$(id -u)" -eq 0 ] || { echo "À lancer en root (sudo)." >&2; exit 1; }
if [ "${1:-}" = "--desinstaller" ]; then
    systemctl disable --now parcinfo-agent.timer 2>/dev/null || true
    rm -rf /opt/parcinfo-agent /etc/parcinfo-agent /var/lib/parcinfo-agent \
           /etc/systemd/system/parcinfo-agent.service /etc/systemd/system/parcinfo-agent.timer
    systemctl daemon-reload
    echo "Agent désinstallé (pensez à révoquer le poste dans ParcInfo)."; exit 0
fi
ARGS=""
while [ $# -gt 0 ]; do
    case "$1" in
        --intervalle) INTERVALLE="$2"; shift 2 ;;
        *) ARGS="$ARGS $1"; shift ;;
    esac
done
command -v python3 >/dev/null || { echo "python3 est requis." >&2; exit 1; }

install -d -m 755 /opt/parcinfo-agent
install -m 755 "$(dirname "$0")/parcinfo-agent.py" /opt/parcinfo-agent/parcinfo-agent.py
install -d -m 700 /etc/parcinfo-agent /var/lib/parcinfo-agent
# Autorité de certification du serveur (certificat interne), si fournie avec l'agent
if [ -f "$(dirname "$0")/parcmaster-ca.crt" ]; then
    install -m 644 "$(dirname "$0")/parcmaster-ca.crt" /etc/parcinfo-agent/ca.crt
fi
if [ -n "$ARGS" ]; then
    # shellcheck disable=SC2086
    python3 /opt/parcinfo-agent/parcinfo-agent.py enregistrer $ARGS
elif [ ! -f /etc/parcinfo-agent/agent.json ]; then
    echo "Premier enregistrement : --serveur et --cle sont obligatoires." >&2; exit 1
fi

cat > /etc/systemd/system/parcinfo-agent.service <<UNIT
[Unit]
Description=Agent ParcInfo (supervision et administration à distance)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
ExecStart=/usr/bin/python3 /opt/parcinfo-agent/parcinfo-agent.py
TimeoutStartSec=3h
UNIT

cat > /etc/systemd/system/parcinfo-agent.timer <<UNIT
[Unit]
Description=Passage périodique de l'agent ParcInfo

[Timer]
OnBootSec=2min
OnUnitActiveSec=${INTERVALLE}min
RandomizedDelaySec=30
Persistent=true

[Install]
WantedBy=timers.target
UNIT

systemctl daemon-reload
systemctl enable --now parcinfo-agent.timer
echo "Agent installé : passage toutes les ${INTERVALLE} minutes (journal : journalctl -u parcinfo-agent)."
