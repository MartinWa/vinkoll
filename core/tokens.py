"""Issue and resolve API tokens.

Only the SHA-256 hash and an 8-character prefix of the secret are stored, so a
leaked database cannot be used to authenticate. The secret itself is returned
exactly once, when the token is issued.
"""

import hashlib
import hmac
import secrets

from django.utils import timezone

from .models import ApiToken


def _digest(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def issue(owner, name: str) -> tuple[ApiToken, str]:
    """Create a token for owner and return it together with its secret, shown once."""
    secret = secrets.token_urlsafe(32)
    token = ApiToken.objects.create(
        owner=owner,
        name=name,
        prefix=secret[:8],
        key_hash=_digest(secret),
    )
    return token, secret


def resolve_token(secret: str):
    """Return the ApiToken row for a valid secret, or None.

    Every candidate sharing the prefix is compared in constant time, and the
    revocation, expiry and owner checks happen only after the hash matches, so
    the response does not reveal which check failed.
    """
    if not secret:
        return None
    digest = _digest(secret)
    candidates = ApiToken.objects.filter(prefix=secret[:8]).select_related("owner")
    for candidate in candidates:
        if not hmac.compare_digest(candidate.key_hash, digest):
            continue
        if candidate.revoked_at is not None:
            return None
        if candidate.expires_at is not None and candidate.expires_at <= timezone.now():
            return None
        return candidate if candidate.owner.is_active else None
    return None


def resolve(secret: str):
    """Return the owner of a valid secret, or None. See :func:`resolve_token`."""
    token = resolve_token(secret)
    return token.owner if token else None
