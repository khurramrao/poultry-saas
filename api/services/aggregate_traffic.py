"""Anonymous aggregate counters: no IP, identifier, cookie or raw URL saved."""
import logging
from functools import wraps
from urllib.parse import urlsplit
from django.db import DatabaseError, transaction
from django.db.models import F
from django.utils import timezone
from api.models.online_shop import OnlineTrafficDaily
from api.services.website_analytics import SOURCES

logger = logging.getLogger(__name__)

def source_for(request):
    source = request.GET.get('utm_source', '').lower()
    if source in SOURCES:
        return source
    try:
        host = (urlsplit(request.META.get('HTTP_REFERER', '')).hostname or '').lower()
    except ValueError:
        return 'unknown'
    for domain, source in [('whatsapp.com','whatsapp'),('wa.me','whatsapp'),('tiktok.com','tiktok'),('facebook.com','facebook'),('fb.com','facebook'),('instagram.com','instagram'),('youtube.com','youtube'),('youtu.be','youtube'),('google.com','google'),('google.com.pk','google')]:
        if host == domain or host.endswith('.'+domain):
            return source
    return 'internal' if host in ('raynoororganics.com','www.raynoororganics.com') else 'other' if host else 'unknown'

def count_event(request, event, offer_key=0):
    if request.user.is_staff or request.user.is_superuser or request.headers.get('Sec-GPC') == '1' or request.headers.get('DNT') == '1':
        return
    if any(word in request.headers.get('User-Agent','').lower() for word in ('bot','crawler','spider','preview','headless','facebookexternalhit')):
        return
    if request.headers.get('Sec-Purpose','').lower().startswith('prefetch') or request.headers.get('Purpose','').lower() == 'prefetch':
        return
    try:
        with transaction.atomic():
            # UPDATE first: one statement for established daily buckets; unique constraint handles races.
            keys = dict(day=timezone.localdate(), event=event, source=source_for(request), offer_key=offer_key or 0)
            qs = OnlineTrafficDaily.objects.filter(**keys)
            if not qs.update(count=F('count')+1):
                row, created = OnlineTrafficDaily.objects.get_or_create(**keys, defaults={'count':1})
                if not created:
                    qs.update(count=F('count')+1)
    except DatabaseError:
        logger.warning('Anonymous traffic counter unavailable', exc_info=True)

def measure_page(event):
    def decorator(view):
        @wraps(view)
        def wrapped(request, *args, **kwargs):
            response = view(request, *args, **kwargs)
            if request.method == 'GET' and response.status_code == 200:
                count_event(request, event, kwargs.get('offer_id', 0))
            return response
        return wrapped
    return decorator
