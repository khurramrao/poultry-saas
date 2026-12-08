"""Read-only public catalogue; deliberately excludes customer data and egg packs."""
import csv
from decimal import Decimal
from django.http import HttpResponse
from django.urls import reverse
from django.utils.html import strip_tags
from django.views.decorators.http import require_safe
from api.models.online_shop import OnlineOffer, OnlineDeliveryZone
from api.services.online_shop import free_available
from api.services.flash_sales import catalogue, quote_flash
from api.templatetags.product_rich_text import plain_product_description

ORIGIN = 'https://raynoororganics.com'
FIELDS = ('id', 'title', 'description', 'availability', 'condition', 'price',
          'link', 'image_link', 'brand', 'sale_price', 'sale_price_effective_date',
          'custom_label_0')


def _text(value, maximum):
    return ' '.join(strip_tags(plain_product_description(value)).split())[:maximum]


def _category_label(code):
    # Use a stable POS category code, not the editable product title.
    code = (code or '').strip().lower()
    return {'ghee': 'Ghee', 'honey': 'Honey', 'spices': 'Spices',
            'butter': 'Butter', 'oils': 'Oils', 'flour': 'Flour'}.get(
                code, code.replace('_', ' ').replace('-', ' ').title())


def _money(value):
    return f'{value:.2f} PKR'


@require_safe
def product_feed(request):
    offers = OnlineOffer.objects.filter(
        is_active=True, product__is_active=True, meta_catalogue_enabled=True,
        pack_size=1, price_per_pack__gt=0, photo_data__isnull=False,
    ).exclude(product__category='egg').exclude(photo_mime='').select_related('product').defer('photo_data')
    rows = []
    zones_active = OnlineDeliveryZone.objects.filter(is_active=True).exists()
    for offer in offers:
        rows.append({'offer': offer, 'stock_packs': free_available(offer.product_id) if zones_active else 0})
    catalogue(rows)
    response = HttpResponse(content_type='text/csv; charset=utf-8')
    response['Cache-Control'] = 'no-store'
    response['X-Content-Type-Options'] = 'nosniff'
    writer = csv.DictWriter(response, fieldnames=FIELDS)
    writer.writeheader()
    for row in rows:
        offer = row['offer']
        title = _text(offer.title or offer.product.name, 200) or offer.product.sku
        description = _text(offer.description or offer.seo_description, 9999) or f'{title}. Available for online ordering from RayNoor Organics in Lahore.'
        image = ORIGIN + reverse('raynoor_offer_photo', args=[offer.pk])
        if offer.photo_updated_at:
            image += '?v=' + str(int(offer.photo_updated_at.timestamp()))
        data = {'id': offer.product.sku, 'title': title, 'description': description,
                'availability': 'in stock' if row['stock_packs'] else 'out of stock',
                'condition': 'new', 'price': _money(offer.price_per_pack),
                'link': ORIGIN + reverse('raynoor_product_detail', args=[offer.pk]),
                'image_link': image, 'brand': 'RayNoor Organics',
                'custom_label_0': _category_label(offer.product.category)}
        flash = row['flash']
        if flash:
            campaign = flash['campaign']
            # Only advertise a public sale if one pack really qualifies for the displayed price.
            # Do not expose personalised coupon codes or customer-specific offers in a public feed.
            if campaign.per_customer_limit is None and campaign.minimum_subtotal <= offer.price_per_pack:
                promo, discount, _ = quote_flash([(offer.product, offer.price_per_pack, 1)], offer.price_per_pack)
                price = offer.price_per_pack - discount
                if promo and promo.pk == campaign.pk and price == flash['price'] and Decimal('0') < price < offer.price_per_pack:
                    data['sale_price'] = _money(price)
                    data['sale_price_effective_date'] = f'{promo.starts_at.isoformat(timespec="minutes")}/{promo.ends_at.isoformat(timespec="minutes")}'
        writer.writerow(data)
    return response
