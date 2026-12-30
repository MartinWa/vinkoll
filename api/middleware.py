"""Keep every /api/ response inside the JSON envelope, in plain English.

API responses carry plain English messages and never consult the Swedish
translation catalogue. Two things can still put a non-English or non-JSON
string on the wire, and this middleware handles both:

- django-ninja answers a wrong method with a plain-text 405 and Django answers
  unmatched or broken requests with HTML error pages; non-JSON error responses
  under /api/ are rebuilt from the status code.
- Messages raised inside cellar/services.py (and other cellar code the API
  calls) are lazy gettext strings the Swedish UI depends on. The whole API
  request therefore runs inside ``translation.override("en")``, which renders
  those lazy messages as their untranslated English source. This override is
  the only translation-framework use left in the API, and it exists solely for
  those cellar-raised messages; API-owned strings are plain ``str`` and never
  translated.

The middleware is listed after LocaleMiddleware in settings so its override
wins over the locale activation for the rest of the request. Lazy messages are
resolved inside the override: error responses are built before the block
exits, and ``Content-Language: en`` is stamped on the response there.
LocaleMiddleware's process_response uses setdefault, so this wins over its sv
default). Non-API responses are untouched.
"""

from django.utils import translation

from .contract import STATUS_CODES, error_response

CONVERTED_STATUSES = {400, 403, 404, 405, 413, 500}


def _is_api_path(path):
    return path == "/api" or path.startswith("/api/")


class ApiEnvelopeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if _is_api_path(request.path):
            with translation.override("en"):
                return self._api_response(request)
        return self.get_response(request)

    def _api_response(self, request):
        response = self.get_response(request)
        if response.status_code in CONVERTED_STATUSES and not response.get(
            "Content-Type", ""
        ).startswith("application/json"):
            code, message = STATUS_CODES.get(response.status_code, ("error", "Request failed"))
            # Built inside the override, so any lazy message resolves to English.
            response = error_response(response.status_code, code, message)
        # Stamped inside the override; LocaleMiddleware's setdefault cannot
        # overwrite it on the way out.
        response["Content-Language"] = "en"
        return response
