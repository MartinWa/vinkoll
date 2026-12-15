from django.core.management.base import BaseCommand

from core.models import LoginAttempt
from core.views import username_key


class Command(BaseCommand):
    help = "Inspect or clear the sign-in attempt counters that throttle the login form."

    def add_arguments(self, parser):
        parser.add_argument(
            "--clear",
            action="store_true",
            help="Delete the counters instead of listing them.",
        )
        parser.add_argument(
            "--username",
            help="Clear one account's counter only; its address counter is kept.",
        )

    def handle(self, *args, clear, username, **options):
        buckets = LoginAttempt.objects.all()
        if username:
            buckets = buckets.filter(key=username_key(username))
        if not clear:
            earliest = buckets.order_by("expires_at").values_list("expires_at", flat=True).first()
            message = f"{buckets.count()} sign-in attempt counters recorded."
            if earliest:
                message += f" The earliest window ends at {earliest.isoformat()}."
            self.stdout.write(f"{message} Clear them with --clear.")
            return
        deleted, _ = buckets.delete()
        self.stdout.write(self.style.SUCCESS(f"Cleared {deleted} sign-in attempt counters."))
