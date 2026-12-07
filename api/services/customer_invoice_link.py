"""Expiring, revocable bearer links; store only the token digest."""
import hashlib
import json
import os
import secrets
from datetime import timedelta
from urllib.parse import urlencode, quote
from django.conf import settings
from django.db import transaction
from django.urls import reverse
from django.utils import timezone
from api.models.customer_invoice_link import CustomerInvoiceLink
from api.models.egg_pos import EggPOSSale


def enabled():
    return not settings.DEBUG and getattr(settings, 'RAYNOOR_PUBLIC_INVOICES_ENABLED', os.environ.get('RAYNOOR_PUBLIC_INVOICES_ENABLED', '') == '1') is True


def digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def identity(sale, data):
    # Invalidate on privileged edits, reversal or restoration, and changed recipient.
    last_correction = sale.correction_history.order_by('-pk').values_list('pk', flat=True).first()
    return digest(json.dumps([sale.pk, sale.customer_id, data['reference'], data['name'], data['phone'], last_correction], ensure_ascii=False))


@transaction.atomic
def issue(sale_id):
    from api.services.invoice_sharing import invoice_data
    sale = EggPOSSale.objects.select_for_update().get(pk=sale_id)
    data = invoice_data(sale)
    token = secrets.token_urlsafe(32)
    CustomerInvoiceLink.objects.update_or_create(sale=sale, defaults={
        'token_digest': digest(token), 'identity_digest': identity(sale, data),
        'expires_at': timezone.now() + timedelta(days=14),
    })
    path = reverse('raynoor_customer_invoice', kwargs={'token': token})
    return 'https://raynoororganics.com' + path, data


def whatsapp_url(data, url):
    if not data['number']:
        return ''
    msg = data['message'] + '\n\n📄 *View your invoice online:*\n' + url
    result = data['chat_url'] + '?' + urlencode({'text': msg}, quote_via=quote)
    if len(result) > 6000:
        msg = f"🌿 *RayNoor Organics*\nDear {data['name']},\nYour invoice {data['reference']} is ready.\n*View your invoice online:*\n{url}\nThank you for choosing RayNoor."
        result = data['chat_url'] + '?' + urlencode({'text': msg}, quote_via=quote)
    return result
