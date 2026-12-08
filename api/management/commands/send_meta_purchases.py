from django.core.management.base import BaseCommand
from django.utils import timezone
from api.models.meta_conversion import MetaPurchaseEvent
from api.services.meta_capi import dispatch, MAX_AGE


class Command(BaseCommand):
    help = 'Retry recent consented Meta Purchase events; purge expired matching data.'

    def handle(self, *args, **options):
        now = timezone.now()
        expired = MetaPurchaseEvent.objects.filter(status='pending', created_at__lte=now-MAX_AGE).update(status='expired', payload={}, last_error='retry window ended')
        ids = list(MetaPurchaseEvent.objects.filter(status='pending', next_attempt_at__lte=now).order_by('created_at').values_list('pk', flat=True)[:100])
        results = {}
        for pk in ids:
            result = dispatch(pk)
            results[result] = results.get(result, 0) + 1
        self.stdout.write(f'Expired: {expired}; retry outcomes: {results}')
