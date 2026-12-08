"""Opt-in Meta storefront events; no customer identity or private tracking tokens in payloads."""
import os
import re
import uuid


def pixel_id():
    value = os.environ.get('RAYNOOR_META_PIXEL_ID', '').strip()
    return value if re.fullmatch(r'[0-9]{10,25}', value) else ''


def allowed(request):
    return bool(pixel_id() and request.COOKIES.get('rn_marketing_consent') == 'yes'
                and not request.user.is_staff and not request.user.is_superuser)


def order_payload(order):
    items = [{'id': line.product.sku, 'quantity': line.pack_count,
              'item_price': float(line.pack_price)}
             for line in order.items.select_related('product')]
    return {'event_id': 'rn-' + uuid.uuid4().hex,
            'params': {'currency': 'PKR', 'value': float(order.subtotal - order.promo_discount),
                       'content_type': 'product', 'content_ids': list(dict.fromkeys(i['id'] for i in items)),
                       'contents': items, 'num_items': sum(i['quantity'] for i in items)}}
