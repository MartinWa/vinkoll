"""Bearer-token authentication for the API, and session-or-bearer access for its docs."""

from functools import wraps

from ninja.security import HttpBearer

from core.tokens import resolve, resolve_token

from .contract import STATUS_CODES, error_response


class BearerAuth(HttpBearer):
    """Resolve the bearer secret to its owner; anything invalid answers 401."""

    def authenticate(self, request, token):
        entry = resolve_token(token)
        if entry is None:
            return None
        request.api_token = entry
        return entry.owner


def docs_auth(view):
    """The docs and the API root accept a logged-in browser session or a bearer token."""

    @wraps(view)
    def wrapper(request, *args, **kwargs):
        if request.user.is_authenticated:
            return view(request, *args, **kwargs)
        header = request.headers.get("Authorization", "")
        scheme, separator, secret = header.partition(" ")
        if scheme.lower() == "bearer" and separator and secret and resolve(secret) is not None:
            return view(request, *args, **kwargs)
        code, message = STATUS_CODES[401]
        return error_response(401, code, message)

    return wrapper
