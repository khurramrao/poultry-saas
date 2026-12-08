"""Short-lived outbox for consented website Purchase conversions."""
from django.db import models
from django.utils import timezone


class MetaPurchaseEvent(models.Model):
    order = models.OneToOneField('api.OnlineOrder', on_delete=models.CASCADE, related_name='meta_purchase_event')
    pixel_id = models.CharField(max_length=25)
    event_id = models.CharField(max_length=40, unique=True)
    payload = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(default=timezone.now)
    next_attempt_at = models.DateTimeField(default=timezone.now, db_index=True)
    attempts = models.PositiveSmallIntegerField(default=0)
    status = models.CharField(max_length=12, default='pending', db_index=True)
    last_error = models.CharField(max_length=80, blank=True)
