"""Shared helpers for the API routers."""

import uuid

from django.utils.translation import gettext_lazy as _

from cellar.models import InventoryEvent

from ..contract import ApiError, envelope


def operation_token(request) -> uuid.UUID:
    """The Idempotency-Key header as a UUID, or a fresh token for this request.

    The services bind the token to the actor and the input fingerprint, so a
    replayed key with an identical body returns the existing operation.
    """
    header = request.headers.get("Idempotency-Key", "").strip()
    if not header:
        return uuid.uuid4()
    try:
        return uuid.UUID(header)
    except ValueError:
        raise ApiError(
            400, "invalid_idempotency_key", _("Idempotency-Key must be a UUID.")
        ) from None


def write_out(operation) -> dict:
    """The uniform write response: the operation receipt and the bottles it touched."""
    bottle_ids = list(
        dict.fromkeys(
            InventoryEvent.objects.filter(operation=operation).values_list("bottle_id", flat=True)
        )
    )
    return {
        **envelope(),
        "operation": {
            "token": operation.token,
            "kind": operation.kind,
            "created_at": operation.created_at,
        },
        "bottle_ids": bottle_ids,
    }
