"""Import the « Pratiques métier » blog now, as the nightly trigger does."""

from django.core.management.base import BaseCommand, CommandError

from accueil import blog


class Command(BaseCommand):
    help = "Importe les derniers articles du blog Pratiques métier."

    def handle(self, *args, **options):
        outcome = blog.run("command")
        if not outcome.succeeded:
            raise CommandError(outcome.detail)
        self.stdout.write(self.style.SUCCESS(outcome.detail))
