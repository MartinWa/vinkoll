"""The JSON envelope every API response shares, and the errors that shape it.

Messages are plain English strings: the API never consults the Swedish
translation catalogue, so no translated string can appear in an API response.
The stable machine-readable part of an error is its ``code``; ``message`` is
meant for a human reader and may change between versions.
"""

import json
from datetime import UTC, datetime

from django.core.serializers.json import DjangoJSONEncoder
from django.http import HttpResponse

CONTRACT_VERSION = "1.0"

STATUS_CODES = {
    400: ("bad_request", "Bad request"),
    401: ("invalid_credentials", "A valid bearer token is required"),
    404: ("not_found", "Resource not found"),
    405: ("method_not_allowed", "Method not allowed"),
    409: ("conflict", "Conflict"),
    413: ("payload_too_large", "Request body too large"),
    422: ("validation_error", "Validation failed"),
    500: ("internal_error", "Internal server error"),
}


class ApiError(Exception):
    def __init__(self, status: int, code: str, message: str, details=None) -> None:
        self.status = status
        self.code = code
        self.message = message
        self.details = details
        super().__init__(message)


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def envelope() -> dict:
    return {"contract_version": CONTRACT_VERSION, "generated_at": utc_now_iso()}


def error_payload(code: str, message: str, details=None) -> dict:
    return {
        **envelope(),
        "error": {"code": code, "message": str(message), "details": details},
    }


def error_response(status: int, code: str, message: str, details=None) -> HttpResponse:
    response = HttpResponse(
        json.dumps(error_payload(code, message, details), cls=DjangoJSONEncoder),
        status=status,
        content_type="application/json",
    )
    if status == 401:
        response["WWW-Authenticate"] = "Bearer"
    return response
