#!/usr/bin/env python3
"""Agent ParcInfo pour Linux (Python 3.6+, bibliothèque standard uniquement).

Lancé en root par un timer systemd toutes les N minutes (voir installer.sh) :
mesures + inventaire quotidien → serveur, puis exécution des tâches reçues et renvoi des résultats.

  parcinfo-agent.py enregistrer --serveur https://parcinfo.entreprise.dz --cle XXXX [--entite DR-EST]
  parcinfo-agent.py            (un passage : rapport + tâches)
"""
import argparse
import hashlib
import json
import os
import platform
import shutil
import socket
import ssl
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone

VERSION = "1.0.0"
CONFIG = "/etc/parcinfo-agent/agent.json"
CA = "/etc/parcinfo-agent/ca.crt"  # autorité de certification du serveur (fournie avec l'agent)
ETAT = "/var/lib/parcinfo-agent/etat.json"
TYPES_FS = {"ext2", "ext3", "ext4", "xfs", "btrfs", "zfs", "f2fs", "vfat", "ntfs", "fuseblk"}


def journal(msg):
    print(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}", flush=True)  # → journalctl -u parcinfo-agent


def lire_json(chemin, defaut=None):
    try:
        with open(chemin, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return defaut


def ecrire_json(obj, chemin, mode=0o600):
    os.makedirs(os.path.dirname(chemin), exist_ok=True)
    tmp = chemin + ".tmp"
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w", encoding="utf-8") as f:
        json.dump(obj, f)
    os.replace(tmp, chemin)


def lire(chemin, defaut=""):
    try:
        with open(chemin, encoding="utf-8", errors="replace") as f:
            return f.read().strip()
    except OSError:
        return defaut


def contexte_ssl():
    return ssl.create_default_context(cafile=CA if os.path.exists(CA) else None)


def api(cfg, methode, chemin, corps=None, jeton=True, timeout=120):
    req = urllib.request.Request(cfg["serveur"].rstrip("/") + chemin, method=methode)
    if jeton:
        req.add_header("Authorization", "Agent " + cfg["jeton"])
    data = None
    if corps is not None:
        data = json.dumps(corps).encode("utf-8")
        req.add_header("Content-Type", "application/json; charset=utf-8")
    with urllib.request.urlopen(req, data=data, timeout=timeout, context=contexte_ssl()) as r:
        return json.loads(r.read().decode("utf-8") or "{}")


# --------------------------------------------------------------------------- mesures
def cpu_pct():
    def echantillon():
        v = [int(x) for x in lire("/proc/stat").splitlines()[0].split()[1:]]
        return sum(v), v[3] + (v[4] if len(v) > 4 else 0)
    t1, i1 = echantillon()
    time.sleep(1)
    t2, i2 = echantillon()
    return round(100 * (1 - (i2 - i1) / max(t2 - t1, 1)), 1)


def ram_pct():
    m = {}
    for l in lire("/proc/meminfo").splitlines():
        k, _, v = l.partition(":")
        m[k] = int(v.split()[0]) if v.split() else 0
    total = m.get("MemTotal", 0)
    return round(100 * (1 - m.get("MemAvailable", total) / total), 1) if total else None


def disques():
    vus, res = set(), []
    for l in lire("/proc/mounts").splitlines():
        dev, point, fs = l.split()[:3]
        if fs not in TYPES_FS or dev in vus or point.startswith(("/snap", "/boot/efi")):
            continue
        vus.add(dev)
        try:
            s = os.statvfs(point)
        except OSError:
            continue
        total, libre = s.f_blocks * s.f_frsize, s.f_bavail * s.f_frsize
        if total:
            res.append({"volume": point, "total_go": round(total / 1e9, 1), "libre_go": round(libre / 1e9, 1),
                        "pct": round(100 * (1 - libre / total), 1)})
    return res


def services(noms):
    etats = {}
    for n in noms or []:
        if shutil.which("systemctl"):
            r = subprocess.run(["systemctl", "is-active", n], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
            etats[n] = r.stdout.decode().strip() or "unknown"
    return etats


def os_version():
    infos = dict(l.split("=", 1) for l in lire("/etc/os-release").splitlines() if "=" in l)
    return f"{infos.get('PRETTY_NAME', platform.system()).strip(chr(34))} (noyau {platform.release()})"


def utilisateur_connecte():
    try:
        r = subprocess.run(["who"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=10)
        noms = sorted({l.split()[0] for l in r.stdout.decode().splitlines() if l.strip()})
        return ", ".join(noms)
    except Exception:
        return ""


def demarrage():
    secondes = float(lire("/proc/uptime", "0").split()[0])
    return datetime.fromtimestamp(time.time() - secondes, timezone.utc).isoformat()


# --------------------------------------------------------------------------- inventaire
def logiciels():
    if shutil.which("dpkg-query"):
        cmd = ["dpkg-query", "-W", "-f", "${db:Status-Abbrev}\t${Package}\t${Version}\t${Maintainer}\n"]
    elif shutil.which("rpm"):
        cmd = ["rpm", "-qa", "--qf", "ii \t%{NAME}\t%{VERSION}-%{RELEASE}\t%{VENDOR}\n"]
    else:
        return []
    r = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    res = []
    for l in r.stdout.decode(errors="replace").splitlines():
        p = l.split("\t")
        if len(p) >= 4 and p[0].startswith("ii"):
            res.append({"nom": p[1], "version": p[2], "editeur": p[3]})
    return res


def inventaire():
    dmi = lambda k: lire(f"/sys/class/dmi/id/{k}")  # noqa: E731
    cpu = next((l.split(":", 1)[1].strip() for l in lire("/proc/cpuinfo").splitlines() if l.startswith("model name")), "")
    ram = next((int(l.split()[1]) for l in lire("/proc/meminfo").splitlines() if l.startswith("MemTotal")), 0)
    reseau = []
    for carte in sorted(os.listdir("/sys/class/net")) if os.path.isdir("/sys/class/net") else []:
        mac = lire(f"/sys/class/net/{carte}/address")
        if carte != "lo" and mac and mac != "00:00:00:00:00:00":
            reseau.append({"carte": carte, "mac": mac.upper()})
    disques_phys = []
    if shutil.which("lsblk"):
        r = subprocess.run(["lsblk", "-dbno", "NAME,SIZE,TYPE,MODEL"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        for l in r.stdout.decode().splitlines():
            p = l.split(None, 3)
            if len(p) >= 3 and p[2] == "disk":
                disques_phys.append({"modele": p[3] if len(p) > 3 else p[0], "taille_go": round(int(p[1]) / 1e9)})
    return {"fabricant": dmi("sys_vendor"), "modele": dmi("product_name"), "numero_serie": dmi("product_serial"),
            "bios": dmi("bios_version"), "processeur": cpu, "ram_go": round(ram / 1024 / 1024),
            "os": os_version(), "architecture": platform.machine(), "domaine": socket.getfqdn(),
            "disques": disques_phys, "reseau": reseau, "logiciels": logiciels()}


def rapport(etat, avec_inventaire):
    r = {"version_agent": VERSION, "os_version": os_version(), "utilisateur_connecte": utilisateur_connecte(),
         "demarrage": demarrage(),
         "mesures": {"cpu": cpu_pct(), "ram": ram_pct(), "disques": disques(),
                     "services": services(etat.get("services_surveilles"))}}
    if avec_inventaire:
        r["inventaire"] = inventaire()
    return r


# --------------------------------------------------------------------------- tâches
def executer(cmd, delai_min=30, shell=False):
    env = dict(os.environ, DEBIAN_FRONTEND="noninteractive")
    try:
        r = subprocess.run(cmd, shell=shell, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                           timeout=max(delai_min, 1) * 60)
        return r.returncode, r.stdout.decode(errors="replace")
    except subprocess.TimeoutExpired as e:
        return -1, f"Délai dépassé ({delai_min} min).\n" + (e.output or b"").decode(errors="replace")


def telecharger(cfg, t, dossier):
    nom = "".join(c if c.isalnum() or c in "._-" else "_" for c in t["nom_fichier"])
    chemin = os.path.join(dossier, nom)
    req = urllib.request.Request(t["fichier"], headers={"Authorization": "Agent " + cfg["jeton"]})
    h = hashlib.sha256()
    with urllib.request.urlopen(req, timeout=1800, context=contexte_ssl()) as r, open(chemin, "wb") as f:
        for bloc in iter(lambda: r.read(1 << 20), b""):
            h.update(bloc)
            f.write(bloc)
    if h.hexdigest() != t.get("sha256", "").lower():
        raise RuntimeError(f"Empreinte SHA-256 incorrecte (attendu {t.get('sha256')}, obtenu {h.hexdigest()}) : refusé.")
    return chemin


def tache(cfg, t, etat):
    delai = t.get("delai_minutes") or 30
    desinstaller = t["type"] == "DESINSTALLER"
    if t["type"] == "INVENTAIRE":
        etat["_inventaire_force"] = True
        return 0, "Inventaire envoyé."
    if t["type"] == "REDEMARRER":
        msg = t.get("message") or "Redémarrage demandé par le service informatique dans 5 minutes."
        return executer(["shutdown", "-r", "+5", msg], 1)
    if t["type"] == "MESSAGE":
        return executer(["wall", t.get("message", "")], 1)
    if desinstaller and t.get("commande_desinstallation"):
        return executer(t["commande_desinstallation"], delai, shell=True)
    m = t.get("methode")
    with tempfile.TemporaryDirectory(prefix="parcinfo-") as d:
        if m == "APT":
            if not desinstaller:
                executer(["apt-get", "update", "-q"], delai)
            return executer(["apt-get", "remove" if desinstaller else "install", "-y", "-q", t["identifiant"]]
                            + (t.get("arguments") or "").split(), delai)
        if m == "DEB":
            if desinstaller:
                raise RuntimeError("Commande de désinstallation non renseignée pour ce paquet.")
            return executer(["apt-get", "install", "-y", "-q", telecharger(cfg, t, d)], delai)
        if m == "SHELL":
            script = os.path.join(d, "script.sh")
            with open(script, "w", encoding="utf-8") as f:
                f.write(t.get("script", ""))
            return executer(["/bin/bash", script], delai)
    raise RuntimeError(f"Méthode non prise en charge sous Linux : {m}")


# --------------------------------------------------------------------------- commandes
def enregistrer(args):
    if not (args.serveur.startswith("https://") or args.serveur.startswith("http://localhost")):
        sys.exit("Le serveur doit être en HTTPS : le jeton de l'agent ne doit pas circuler en clair.")
    cfg = {"serveur": args.serveur.rstrip("/")}
    r = api(cfg, "POST", "/api/postes/enregistrer/", {
        "cle_enrolement": args.cle, "hostname": socket.gethostname().split(".")[0], "os": "LINUX",
        "os_version": os_version(), "version_agent": VERSION, "entite": args.entite,
        "numero_serie": lire("/sys/class/dmi/id/product_serial")}, jeton=False)
    cfg.update(jeton=r["jeton"], identifiant=r["identifiant"])
    ecrire_json(cfg, CONFIG)
    if os.path.exists(ETAT):
        os.remove(ETAT)
    print(f"Poste enregistré (statut : {r['statut']}).")
    if r["statut"] != "ACTIF":
        print("Il doit être approuvé dans ParcInfo : Administration › Postes supervisés.")


def passage():
    cfg = lire_json(CONFIG)
    if not cfg or not cfg.get("jeton"):
        sys.exit("Agent non enregistré : lancer « parcinfo-agent.py enregistrer ».")
    etat = lire_json(ETAT, {"services_surveilles": [], "inventaire_requis": True})
    avec_inv = bool(etat.get("inventaire_requis"))
    try:
        rep = api(cfg, "POST", "/api/postes/rapport/", rapport(etat, avec_inv))
    except urllib.error.HTTPError as e:
        journal("Jeton refusé : poste révoqué ou à réenregistrer." if e.code == 401 else f"Erreur serveur {e.code}.")
        return 2
    except (urllib.error.URLError, OSError) as e:
        journal(f"Serveur injoignable : {e}")
        return 2
    etat = {"services_surveilles": rep.get("services_surveilles", []), "inventaire_requis": rep.get("inventaire_requis")}
    ecrire_json(etat, ETAT)
    if rep.get("statut") != "ACTIF":
        return 0
    for t in rep.get("taches", []):
        try:
            code, sortie = tache(cfg, t, etat)
        except Exception as e:  # noqa: BLE001 – toute erreur est renvoyée au serveur
            code, sortie = -1, f"Erreur : {e}"
        ok = code in (t.get("codes_succes") or [0])
        try:
            api(cfg, "POST", f"/api/postes/taches/{t['id']}/resultat/",
                {"reussie": ok, "code_retour": code, "sortie": sortie[-20000:]})
        except Exception as e:  # noqa: BLE001
            journal(f"Résultat de la tâche {t['id']} non transmis : {e}")
        journal(f"Tâche {t['id']} ({t['type']} {t.get('nom', '')}) : code {code} → {'réussie' if ok else 'échec'}")
    if (etat.pop("_inventaire_force", False) or etat.get("inventaire_requis")) and not avec_inv:
        try:
            rep = api(cfg, "POST", "/api/postes/rapport/", rapport(etat, True))
            etat["inventaire_requis"] = rep.get("inventaire_requis")
            ecrire_json(etat, ETAT)
        except Exception as e:  # noqa: BLE001
            journal(f"Échec de l'envoi de l'inventaire : {e}")
    return 0


def main():
    if os.geteuid() != 0:
        sys.exit("L'agent doit être lancé en root.")
    p = argparse.ArgumentParser(description="Agent ParcInfo")
    sous = p.add_subparsers(dest="commande")
    e = sous.add_parser("enregistrer")
    e.add_argument("--serveur", required=True)
    e.add_argument("--cle", required=True)
    e.add_argument("--entite", default="")
    args = p.parse_args()
    if args.commande == "enregistrer":
        enregistrer(args)
        return 0
    return passage()


if __name__ == "__main__":
    sys.exit(main())
