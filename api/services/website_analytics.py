"""Marketing attribution only; never used for order eligibility or financial calculations."""
import re
from urllib.parse import urlencode
from django.urls import reverse

SOURCES = {'whatsapp':'message', 'tiktok':'social', 'facebook':'social', 'instagram':'social', 'youtube':'social', 'google':'organic', 'email':'email'}
DOMAIN = 'https://raynoororganics.com'


def clean_slug(value):
    value = (value or '').strip().lower()
    return value if re.fullmatch(r'[a-z][a-z0-9_-]{0,63}', value) and not re.search(r'\d{7,}', value) else ''


def attribution(request):
    if request.COOKIES.get('rn_analytics_consent') != 'yes' or request.user.is_staff or request.user.is_superuser:
        return '', ''
    source = request.COOKIES.get('rn_utm_source', '')
    if source not in SOURCES:
        return '', ''
    return source, clean_slug(request.COOKIES.get('rn_utm_campaign', ''))


def tracking_link(source, campaign='', content='', offer_id=None):
    args = {'utm_source': source, 'utm_medium': SOURCES[source]}
    if campaign: args['utm_campaign'] = campaign
    if content: args['utm_content'] = content
    path = reverse('raynoor_product_detail', kwargs={'offer_id':offer_id}) if offer_id else reverse('raynoor_store')
    return DOMAIN + path + '?' + urlencode(args)


def item_payload(offer, quantity=1):
    return {'item_id': offer.product.sku, 'item_name': offer.title or offer.product.name,
            'item_variant': str(offer.pack_size), 'price': float(offer.price_per_pack), 'quantity': quantity}
