from django.core.management.base import BaseCommand
from django.db import transaction
from django.utils import timezone

from accounts.models import PendingStudentRegistration, User


class Command(BaseCommand):
    help = 'Delete student accounts that remain unactivated for more than 3 days.'

    def handle(self, *args, **options):
        now = timezone.now()
        expired_user_ids = list(
            PendingStudentRegistration.objects.filter(
                expires_at__lte=now,
            ).values_list('user_id', flat=True)
        )

        with transaction.atomic():
            if expired_user_ids:
                User.objects.filter(id__in=expired_user_ids).delete()

        self.stdout.write(
            self.style.SUCCESS(
                f'Removed {len(expired_user_ids)} expired student account(s).'
            )
        )
