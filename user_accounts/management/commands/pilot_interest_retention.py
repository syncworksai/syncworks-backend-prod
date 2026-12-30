import json
from django.core.management.base import BaseCommand, CommandError

from user_accounts.services.pilot_interest_privacy import PrivacyUnavailable, retention_sweep


class Command(BaseCommand):
    help = "Count due pilot-interest retention work; --apply is explicitly guarded and bounded."

    def add_arguments(self, parser):
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--limit", type=int, default=500)

    def handle(self, *args, **options):
        try:
            result = retention_sweep(apply=options["apply"], limit=options["limit"])
        except (PrivacyUnavailable, ValueError) as exc:
            raise CommandError(str(exc))
        self.stdout.write(json.dumps(result, sort_keys=True))
