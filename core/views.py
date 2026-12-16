import hashlib
import hmac
import math
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.decorators import login_not_required
from django.contrib.auth.views import LoginView
from django.db import DatabaseError, connection, transaction
from django.db.models import F
from django.http import JsonResponse
from django.utils import timezone
from django.utils.decorators import method_decorator
from django.views.decorators.debug import sensitive_post_parameters

from .models import LoginAttempt


def bucket_key(value):
    return hmac.new(settings.SECRET_KEY.encode(), value.encode(), hashlib.sha256).hexdigest()


def username_key(username):
    return bucket_key("user:" + username.strip().casefold()[:150])


def request_buckets(request):
    # REMOTE_ADDR is the direct peer, never a browser-supplied forwarding header. With one
    # shared proxy in front, every client shares this bucket, so it carries a far higher
    # limit than the per-account one: a household is never locked out by one client, and a
    # distributed attempt is still bounded.
    return [
        (bucket_key("ip:" + request.META.get("REMOTE_ADDR", "")), settings.LOGIN_ATTEMPT_IP_LIMIT),
        (username_key(request.POST.get("username", "")), settings.LOGIN_ATTEMPT_LIMIT),
    ]


@method_decorator(login_not_required, name="dispatch")
@method_decorator(sensitive_post_parameters("password"), name="dispatch")
class ThrottledLoginView(LoginView):
    template_name = "registration/login.html"

    def post(self, request, *args, **kwargs):
        now = timezone.now()
        limited = request_buckets(request)
        with transaction.atomic():
            LoginAttempt.objects.filter(expires_at__lte=now).delete()
            buckets = [
                LoginAttempt.objects.get_or_create(
                    key=key,
                    defaults={
                        "expires_at": now
                        + timedelta(seconds=settings.LOGIN_ATTEMPT_WINDOW_SECONDS),
                    },
                )[0]
                for key, _ in limited
            ]
            blocked = [
                bucket
                for bucket, (_, limit) in zip(buckets, limited, strict=True)
                if bucket.count >= limit
            ]
            if blocked:
                # A bound form would authenticate blocked credentials when the template renders.
                response = self.render_to_response(
                    self.get_context_data(
                        form=self.get_form_class()(request=request), throttled=True
                    ),
                    status=429,
                )
                # The wait that helps is the slowest blocking bucket, not the whole window.
                remaining = max(bucket.expires_at - now for bucket in blocked)
                response["Retry-After"] = str(max(1, math.ceil(remaining.total_seconds())))
                return response
            LoginAttempt.objects.filter(key__in=[bucket.key for bucket in buckets]).update(
                count=F("count") + 1
            )
        return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        # Keep the address bucket for its bounded window; reset this successfully verified user.
        username = self.request.POST.get("username", "")
        LoginAttempt.objects.filter(key=username_key(username)).delete()
        return super().form_valid(form)


@login_not_required
def health(request):
    # Reachable only on the private Docker network; no accounts, versions or cellar data.
    try:
        with connection.cursor() as cursor:
            cursor.execute("SELECT 1 FROM django_migrations LIMIT 1")
            cursor.fetchone()
    except DatabaseError:
        return JsonResponse({"status": "unavailable"}, status=503)
    return JsonResponse({"status": "ok"})
