"""Opt-in Purchase only. Never send contact fields, private URLs, or tokens in logs."""
import json
import logging
import os
import re
from datetime import timedelta
from urllib.error import HTTPError
from urllib.request import Request, build_opener, HTTPRedirectHandler

from django.db import transaction
from django.db.models import F
from django.utils import timezone

from api.models.meta_conversion import MetaPurchaseEvent
from api.services.meta_pixel import allowed, pixel_id

logger = logging.getLogger(__name__)
HOSTS = {'raynoororganics.com', 'www.raynoororganics.com'}
MAX_AGE = timedelta(hours=1)
MAX_ATTEMPTS = 3


def access_token():
    return os.environ.get('RAYNOOR_META_ACCESS_TOKEN', '').strip()


def enqueue_purchase(request, order, purchase):
    """Call inside checkout transaction; failure must never block order placement."""
    try:
        if (not access_token() or not allowed(request)
                or request.COOKIES.get('rn_meta_server_consent') != 'yes'):
            return
        # Railway terminates TLS before forwarding to Gunicorn. Do not change
        # the global Django proxy/security settings for this integration.
        secure = request.is_secure() or (bool(os.environ.get('RAILWAY_ENVIRONMENT_ID'))
                  and request.META.get('HTTP_X_FORWARDED_PROTO') == 'https')
        if not secure:
            return
        host = request.get_host().lower()
        if host not in HOSTS:
            return
        ua = request.META.get('HTTP_USER_AGENT', '').strip()
        if not ua or len(ua) > 1024 or any(ord(c) < 32 for c in ua):
            return
        data = {'client_user_agent': ua}
        for key in ('fbp', 'fbc'):
            raw = request.COOKIES.get('_' + key, '')
            if re.fullmatch(r'fb\.[0-9]+\.[0-9]{10,16}\.[A-Za-z0-9_-]{1,500}', raw):
                data[key] = raw
        # Without a matching browser identifier we intentionally keep browser-only tracking.
        if len(data) == 1:
            return
        payload = {'event_name': 'Purchase', 'event_time': int(order.created_at.timestamp()),
                   'event_id': purchase['event_id'], 'action_source': 'website',
                   'event_source_url': 'https://' + host + '/api/shop/order-confirmed/',
                   'user_data': data, 'custom_data': purchase['params']}
        with transaction.atomic():
            event, created = MetaPurchaseEvent.objects.get_or_create(order=order, defaults={
                'pixel_id': pixel_id(), 'event_id': purchase['event_id'], 'payload': payload})
            if created:
                transaction.on_commit(lambda pk=event.pk: dispatch(pk), robust=True)
    except Exception:
        # Do not log exception text: network or database errors may expose identifiers.
        logger.warning('RayNoor CAPI enqueue failed; checkout continues')


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def post_event(dataset, token, event):
    # Credentials remain in the Authorization header, not the URL or logs.
    req = Request(f'https://graph.facebook.com/v25.0/{dataset}/events',
                  data=json.dumps({'data': [event]}).encode('utf-8'),
                  headers={'Authorization': 'Bearer ' + token, 'Content-Type': 'application/json'}, method='POST')
    with build_opener(NoRedirect()).open(req, timeout=3) as response:
        result = json.loads(response.read(65536))
    return result.get('events_received') == 1


def dispatch(pk):
    """Claim one row atomically. Retry with same ID; drop matching data after use."""
    try:
        now = timezone.now()
        event = MetaPurchaseEvent.objects.filter(pk=pk, status='pending').first()
        if not event:
            return 'skipped'
        if event.created_at <= now - MAX_AGE or event.attempts >= MAX_ATTEMPTS:
            MetaPurchaseEvent.objects.filter(pk=pk, status='pending').update(status='expired', payload={}, last_error='retry window ended')
            return 'expired'
        token = access_token()
        if not token or event.pixel_id != pixel_id():
            return 'skipped'
        # Lease prevents overlapping workers and retries after an interrupted process.
        claim = MetaPurchaseEvent.objects.filter(pk=pk, status='pending', next_attempt_at__lte=now, attempts=event.attempts).update(
            attempts=F('attempts') + 1, next_attempt_at=now + timedelta(minutes=5))
        if not claim:
            return 'skipped'
        error = ''
        try:
            if post_event(event.pixel_id, token, event.payload):
                MetaPurchaseEvent.objects.filter(pk=pk).update(status='sent', payload={}, last_error='')
                return 'sent'
            error = 'unexpected API response'
        except HTTPError as exc:
            error = 'HTTP ' + str(exc.code)
        except Exception:
            error = 'network or response error'
        terminal = event.attempts + 1 >= MAX_ATTEMPTS
        updates = {'last_error': error}
        if terminal:
            updates.update(status='expired', payload={})
        MetaPurchaseEvent.objects.filter(pk=pk).update(**updates)
        logger.warning('RayNoor CAPI purchase not acknowledged (%s)', error)
        return 'failed'
    except Exception:
        logger.warning('RayNoor CAPI dispatch failed; checkout continues')
        return 'failed'
