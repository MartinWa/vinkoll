"""Shared helpers for the API routers."""

import uuid

from django.db import transaction

from cellar.models import InventoryEvent, InventoryOperation
from cellar.services import ChangedReceiptError

from ..contract import ApiError, envelope


class _IdempotencyConflict(Exception):
    """Raised inside the write transaction to roll back a changed-body replay."""


def idempotency_key(request):
    """The Idempotency-Key header as ``(UUID, supplied)``, else a fresh UUID."""
    header = request.headers.get("Idempotency-Key", "").strip()
    if not header:
        return uuid.uuid4(), False
    try:
        return uuid.UUID(header), True
    except ValueError:
        raise ApiError(400, "invalid_idempotency_key", "Idempotency-Key must be a UUID.") from None


def run_write(request, kind, service, **kwargs):
    """Run one service write with strict Idempotency-Key semantics.

    Same key + identical body replays the original operation. Same key with a
    different body, a different owner or a different operation kind answers 409
    and writes nothing. cellar/services deliberately derives a replacement
    token when a key exists with a different fingerprint (browser drafts); that
    surfaces here as ``operation.token != key`` and is rolled back, because the
    API promises strict replay semantics. Changed input that fails validation
    before an operation can be returned raises ``ChangedReceiptError`` for the
    same response. The service calls are themselves atomic, so the outer block
    nests as a savepoint and the rollback undoes the whole write.
    """
    key, supplied = idempotency_key(request)
    if supplied:
        existing = InventoryOperation.objects.filter(token=key).first()
        if existing is not None and (existing.actor_id != request.auth.pk or existing.kind != kind):
            raise ApiError(
                409,
                "idempotency_key_reused",
                "Idempotency-Key is already bound to a different user or operation.",
            )
    try:
        with transaction.atomic():
            operation = service(token=key, actor=request.auth, **kwargs)
            if supplied and operation.token != key:
                # receipt() derived a replacement token: the key exists with a
                # different fingerprint. Roll back and answer 409.
                raise _IdempotencyConflict
    except _IdempotencyConflict, ChangedReceiptError:
        raise ApiError(
            409,
            "idempotency_key_reused",
            "Idempotency-Key was already used with a different request body.",
        ) from None
    return write_out(operation)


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
