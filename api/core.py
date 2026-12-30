"""The Vinkoll HTTP API: a django-ninja application mounted at /api/v1/.

Every response carries the contract envelope, and every error — authentication,
validation, domain and database — is converted to the same JSON error shape, so
an API client never receives the HTML login or session-expired pages.
"""

import json
import logging

from django.core.exceptions import ObjectDoesNotExist, RequestDataTooBig
from django.core.exceptions import ValidationError as DjangoValidationError
from django.core.serializers.json import DjangoJSONEncoder
from django.db import IntegrityError, OperationalError
from django.http import Http404, JsonResponse
from django.utils.translation import gettext_lazy as _
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods
from ninja import NinjaAPI
from ninja.errors import AuthenticationError, HttpError
from ninja.errors import ValidationError as NinjaValidationError

from cellar.services import ChooseBottleGroup, StaleBottleError

from .auth import BearerAuth, docs_auth
from .contract import STATUS_CODES, ApiError, envelope, error_response
from .routers import bottles, locations, meta, reviews, timeline, wines

logger = logging.getLogger("django")

API_VERSION = "1.0.0"

api = NinjaAPI(
    title="Vinkoll API",
    version=API_VERSION,
    description="The shared wine cellar over bearer-token authenticated JSON.",
    openapi_url="/openapi.json",
    docs_url="/docs",
    urls_namespace="api-v1",
    auth=BearerAuth(),
    docs_decorator=docs_auth,
)


def _from_status(status, details=None):
    code, message = STATUS_CODES.get(status, ("error", _("Request failed")))
    return error_response(status, code, message, details)


def _safe_json(value):
    """Error details must survive json.dumps whatever pydantic put in them."""
    return json.loads(json.dumps(value, cls=DjangoJSONEncoder, default=str))


def _handle_api_error(request, exc):
    return error_response(exc.status, exc.code, exc.message, _safe_json(exc.details))


def _handle_authentication(request, exc):
    return _from_status(401)


def _handle_http_error(request, exc):
    return _from_status(exc.status_code)


def _handle_ninja_validation(request, exc):
    return _from_status(422, _safe_json(exc.errors))


def _handle_django_validation(request, exc):
    # InventoryError and model/form validation share Django's ValidationError shape.
    if hasattr(exc, "message_dict"):
        details = {
            field: [str(message) for message in messages]
            for field, messages in exc.message_dict.items()
        }
    else:
        details = [str(message) for message in exc.messages]
    return error_response(422, "validation_error", "; ".join(str(m) for m in exc.messages), details)


def _handle_stale_bottle(request, exc):
    return error_response(409, "stale_bottle", "; ".join(str(m) for m in exc.messages))


def _handle_choose_group(request, exc):
    groups = [
        {
            "bottle_ids": [bottle.pk for bottle in group["bottles"]],
            "count": group["count"],
            "vintage_kind": group["bottle"].vintage_kind,
            "vintage_year": group["bottle"].vintage_year,
            "location_id": group["bottle"].location_id,
            "location_name": group["bottle"].location.name if group["bottle"].location else None,
            "purchase_price": str(group["bottle"].purchase_price)
            if group["bottle"].purchase_price is not None
            else None,
        }
        for group in exc.groups
    ]
    return error_response(
        409, "choose_bottle_group", "; ".join(str(m) for m in exc.messages), groups
    )


def _handle_not_found(request, exc):
    return _from_status(404)


def _handle_integrity_error(request, exc):
    return error_response(
        409,
        "conflict",
        _("This change conflicts with saved data; review the input and retry."),
    )


def _handle_operational_error(request, exc):
    if "locked" in str(exc).lower():
        # SQLite serializes writers; a competing write held the lock too long.
        logger.warning("Database lock during API request: %s", exc)
        return error_response(409, "database_busy", _("The cellar is busy; retry the request."))
    logger.exception("Database error during API request", exc_info=exc)
    return _from_status(500)


def _handle_too_large(request, exc):
    return _from_status(413)


def _handle_unexpected(request, exc):
    logger.exception("Unhandled API error", exc_info=exc)
    return _from_status(500)


api.add_exception_handler(ApiError, _handle_api_error)
api.add_exception_handler(AuthenticationError, _handle_authentication)
api.add_exception_handler(HttpError, _handle_http_error)
api.add_exception_handler(NinjaValidationError, _handle_ninja_validation)
api.add_exception_handler(DjangoValidationError, _handle_django_validation)
api.add_exception_handler(StaleBottleError, _handle_stale_bottle)
api.add_exception_handler(ChooseBottleGroup, _handle_choose_group)
api.add_exception_handler(ObjectDoesNotExist, _handle_not_found)
api.add_exception_handler(Http404, _handle_not_found)
api.add_exception_handler(IntegrityError, _handle_integrity_error)
api.add_exception_handler(OperationalError, _handle_operational_error)
api.add_exception_handler(RequestDataTooBig, _handle_too_large)
api.add_exception_handler(Exception, _handle_unexpected)

api.add_router("", meta.router)
api.add_router("", wines.router)
api.add_router("", bottles.router)
api.add_router("", reviews.router)
api.add_router("", locations.router)
api.add_router("", timeline.router)


@csrf_exempt
@docs_auth
@require_http_methods(["GET"])
def api_root(request):
    """GET /api/v1/ — ninja's own root only raises Http404, which would render HTML."""
    return JsonResponse(
        {**envelope(), "name": "Vinkoll API", "version": API_VERSION, "docs": "docs"}
    )


@csrf_exempt
def api_not_found(request, unmatched=""):
    """Any other /api/ path answers with the JSON envelope, for every method."""
    return _from_status(404)
