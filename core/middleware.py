"""Mémorise l'utilisateur et l'adresse IP de la requête en cours (pour l'audit et l'horodatage)."""
import contextvars

_utilisateur = contextvars.ContextVar("utilisateur_courant", default=None)
_ip = contextvars.ContextVar("ip_courante", default=None)


def utilisateur_courant():
    return _utilisateur.get()


def ip_courante():
    return _ip.get()


def ip_de_requete(request):
    fwd = request.META.get("HTTP_X_FORWARDED_FOR")
    return fwd.split(",")[0].strip() if fwd else request.META.get("REMOTE_ADDR")


class UtilisateurCourantMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        t1 = _utilisateur.set(getattr(request, "user", None))
        t2 = _ip.set(ip_de_requete(request))
        try:
            return self.get_response(request)
        finally:
            _utilisateur.reset(t1)
            _ip.reset(t2)
