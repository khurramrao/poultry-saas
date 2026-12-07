"""Public, automatic percentage promotions. One campaign per order, no stacking.
Regular prices are untouched; previews are advisory; checkout locks the campaign(s).
"""
from decimal import Decimal, ROUND_HALF_UP
from django.db.models import Sum, Count
from django.utils import timezone
from api.models.online_shop import OnlinePromotion, OnlineOrder, OnlineOffer
from api.services.online_promotions import _quote, normalize_phone

ZERO = Decimal('0.00')


def active_campaigns(*, lock=False, homepage=False):
    now = timezone.now()
    qs = OnlinePromotion.objects.filter(is_flash=True, is_active=True, starts_at__lte=now, ends_at__gt=now,
                                        discount_type='percent', eligibility='all', discount_value__gt=0, discount_value__lte=100).order_by('pk')
    if homepage:
        qs = qs.filter(show_on_home=True)
    if lock:
        qs = qs.select_for_update()
    return list(qs.prefetch_related('products', 'categories'))


def scope(promo):
    return {p.pk for p in promo.products.all()}, {c.code for c in promo.categories.all()}


def qualifies(product, selection):
    products, categories = selection
    # Public campaigns require an explicit scope; never accidentally discount everything.
    return product.pk in products or product.category in categories


def usage(promo):
    return promo.orders.exclude(status__in=[OnlineOrder.CANCELLED, OnlineOrder.EXPIRED]).aggregate(
        uses=Count('pk'), packs=Sum('flash_packs', default=0), discount=Sum('promo_discount', default=ZERO))


def quote_flash(lines, subtotal, phone='', *, lock=False):
    """lines: (product, regular line amount, pack count); return promo, discount, packs."""
    campaigns = active_campaigns(lock=lock)
    if campaigns and phone:
        phone = normalize_phone(phone)
    best = (None, ZERO, 0)
    for promo in campaigns:
        selection = scope(promo)
        eligible = [(p, amount, count) for p, amount, count in lines if qualifies(p, selection)]
        packs = sum(count for _, _, count in eligible)
        if not packs:
            continue
        if promo.flash_pack_limit is not None and usage(promo)['packs'] + packs > promo.flash_pack_limit:
            continue
        try:
            _, discount = _quote(promo, phone, [(p, amount) for p, amount, _ in eligible], subtotal)
        except ValueError:
            continue
        if discount > best[1]:
            best = (promo, discount, packs)
    return best


def cart_preview(rows, subtotal, *, phone='', mixed=False, issue=''):
    if mixed or issue or not rows:
        return {}
    try:
        promo, discount, _ = quote_flash([(r['offer'].product, r['amount'], r['count']) for r in rows], subtotal, phone)
    except ValueError:
        # Invalid input is handled by checkout, not by the display-only preview.
        promo, discount, _ = quote_flash([(r['offer'].product, r['amount'], r['count']) for r in rows], subtotal)
    return {'flash_preview': promo, 'flash_discount': discount, 'flash_subtotal': subtotal-discount}


def catalogue(rows, *, homepage=False):
    """Attach an indicative per-pack offer to in-stock products, never to pre-bookings."""
    campaigns = []
    for p in active_campaigns(homepage=homepage):
        used = usage(p)
        if (p.total_limit is not None and used['uses'] >= p.total_limit or
                p.flash_pack_limit is not None and used['packs'] >= p.flash_pack_limit or
                p.budget is not None and used['discount'] >= p.budget):
            continue
        campaigns.append((p, scope(p), used))
    for row in rows:
        row['flash'] = None
        offer = row['offer']
        if not row['stock_packs'] or offer.price_per_pack <= 0:
            continue
        for p, selection, used in campaigns:
            if not qualifies(offer.product, selection):
                continue
            discount = (offer.price_per_pack * p.discount_value / 100).quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
            if p.maximum_discount is not None:
                discount = min(discount, p.maximum_discount)
            if discount <= 0 or (p.budget is not None and used['discount'] + discount > p.budget):
                continue
            old = row['flash']
            if not old or discount > old['saving']:
                row['flash'] = {'campaign':p, 'saving':discount, 'price':offer.price_per_pack-discount,
                                'percent': (discount*100/offer.price_per_pack).quantize(Decimal('0.1'), rounding=ROUND_HALF_UP)}
    choices = [r['flash'] for r in rows if r['flash']]
    return {'flash_banner': min((x['campaign'] for x in choices), key=lambda p:p.ends_at, default=None),
            'flash_max_percent': max((x['percent'] for x in choices), default=ZERO)}


def homepage_banner():
    campaigns = active_campaigns(homepage=True)
    if not campaigns:
        return {}
    from django.db.models import Q
    from api.services.online_shop import free_available
    products, categories = set(), set()
    for p in campaigns:
        ids, cats = scope(p)
        products.update(ids); categories.update(cats)
    offers = OnlineOffer.objects.filter(is_active=True, product__is_active=True).filter(Q(product_id__in=products) | Q(product__category__in=categories)).select_related('product').defer('photo_data')
    rows = [{'offer':o, 'stock_packs': free_available(o.product_id)//o.pack_size} for o in offers]
    return catalogue(rows, homepage=True)


def cost_warnings(promo):
    """Owner-only advisory using highest current source-lot cost, not an exact margin guarantee."""
    from django.db.models import Max, Q
    from api.models.egg_pos import EggPOSInventoryLot
    from api.services.egg_pos_mixed_sources import source_ids
    products, categories = scope(promo)
    offers = OnlineOffer.objects.filter(is_active=True, product__is_active=True).filter(Q(product_id__in=products) | Q(product__category__in=categories)).select_related('product').defer('photo_data')
    today = timezone.localdate()
    warnings = []
    for offer in offers:
        cost = EggPOSInventoryLot.objects.filter(product_id__in=source_ids(offer.product_id), quantity_remaining__gt=0, received_date__lte=today).filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=today)).aggregate(cost=Max('unit_cost'))['cost']
        if cost is None:
            warnings.append(f'{offer}: no current lot cost available.')
        elif offer.price_per_pack * (1-promo.discount_value/100) < cost * offer.pack_size:
            warnings.append(f'{offer}: potential sale price is below the highest current stock-lot cost.')
    return warnings
