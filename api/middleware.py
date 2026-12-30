"""Keep every /api/ response inside the JSON envelope.

django-ninja answers a wrong method with a plain-text 405 and Django answers
unmatched or broken requests with HTML error pages. API clients must never
receive those, so non-JSON error responses under /api/ are rebuilt from the
status code.
"""

from django.utils.translation import gettext_lazy as _

from .contract import STATUS_CODES, error_response

CONVERTED_STATUSES = {400, 403, 404, 405, 413, 500}


class ApiEnvelopeMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        response = self.get_response(request)
        if (
            request.path.startswith("/api/")
            and response.status_code in CONVERTED_STATUSES
            and not response.get("Content-Type", "").startswith("application/json")
        ):
            code, message = STATUS_CODES.get(response.status_code, ("error", _("Request failed")))
            return error_response(response.status_code, code, message)
        return response
