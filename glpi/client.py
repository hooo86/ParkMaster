"""Client minimal de l'API REST de GLPI (9.5 / 10.x) : session, lecture paginée."""
import json
import ssl
import urllib.error
import urllib.parse
import urllib.request


class ErreurGlpi(Exception):
    pass


class ClientGlpi:
    PAGE = 500

    def __init__(self, url, app_token, user_token, verifier_ssl=True, timeout=60):
        url = (url or "").strip().rstrip("/")
        if not url:
            raise ErreurGlpi("Adresse du serveur GLPI non renseignée.")
        if url.endswith("apirest.php"):
            url = url[: -len("apirest.php")].rstrip("/")
        self.base = url + "/apirest.php"
        self.app_token, self.user_token = (app_token or "").strip(), (user_token or "").strip()
        if not self.user_token:
            raise ErreurGlpi("Jeton d'API utilisateur GLPI non renseigné.")
        self.timeout = timeout
        self.ssl = ssl.create_default_context() if verifier_ssl else ssl._create_unverified_context()  # noqa: S323
        self.session = None

    def _requete(self, chemin, params=None, entetes=None):
        url = f"{self.base}/{chemin}"
        if params:
            url += "?" + urllib.parse.urlencode(params)
        h = {"Content-Type": "application/json", "Accept": "application/json"}
        if self.app_token:
            h["App-Token"] = self.app_token
        if self.session:
            h["Session-Token"] = self.session
        h.update(entetes or {})
        req = urllib.request.Request(url, headers=h, method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout, context=self.ssl) as r:
                corps = r.read().decode("utf-8") or "null"
                return json.loads(corps), r.headers
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")[:300]
            raise ErreurGlpi(f"GLPI a répondu {e.code} sur {chemin} : {detail}") from e
        except (urllib.error.URLError, OSError) as e:
            raise ErreurGlpi(f"Serveur GLPI injoignable ({self.base}) : {e}") from e

    def ouvrir(self):
        data, _ = self._requete("initSession", {"get_full_session": "false"},
                                {"Authorization": f"user_token {self.user_token}"})
        self.session = (data or {}).get("session_token")
        if not self.session:
            raise ErreurGlpi("GLPI n'a pas ouvert de session (jetons refusés ?).")
        # Toutes les entités visibles par le compte, sous-entités comprises
        try:
            self._requete("changeActiveEntities", {"entities_id": "all", "is_recursive": "true"})
        except ErreurGlpi:
            pass
        return self

    def fermer(self):
        if self.session:
            try:
                self._requete("killSession")
            except ErreurGlpi:
                pass
            self.session = None

    def __enter__(self):
        return self.ouvrir()

    def __exit__(self, *exc):
        self.fermer()

    def profil(self):
        data, _ = self._requete("getFullSession")
        s = (data or {}).get("session", {})
        return {"login": s.get("glpiname"), "version": s.get("glpi_version") or s.get("glpiversion")}

    def lister(self, itemtype):
        """Tous les objets d'un type, page par page (les objets supprimés et gabarits sont exclus)."""
        debut = 0
        while True:
            data, entetes = self._requete(itemtype, {
                "range": f"{debut}-{debut + self.PAGE - 1}", "expand_dropdowns": "false",
                "get_hateoas": "false", "is_deleted": "0"})
            if not data:
                return
            if isinstance(data, dict):  # message d'erreur ou objet unique
                raise ErreurGlpi(f"Réponse inattendue pour {itemtype} : {str(data)[:200]}")
            for item in data:
                if item.get("is_template") or item.get("is_deleted"):
                    continue
                yield item
            total = None
            plage = (entetes or {}).get("Content-Range") if entetes else None
            if plage and "/" in plage:
                total = int(plage.rsplit("/", 1)[1])
            debut += self.PAGE
            if len(data) < self.PAGE or (total is not None and debut >= total):
                return
