"""Private coupon quotes. Final redemption is serialized on the campaign row."""
import re
from datetime import datetime, time, timedelta
from decimal import Decimal, ROUND_HALF_UP
from django.db.models import Sum
from django.utils import timezone
from api.models.online_shop import OnlinePromotion, OnlineOrder


def normalize_phone(raw):
    value = re.sub(r'[\s\-()]', '', raw or '')
    if value.startswith('+92'):
        value = '0' + value[3:]
    elif value.startswith('92'):
        value = '0' + value[2:]
    if not re.fullmatch(r'03\d{9}', value):
        raise ValueError('Enter a valid Pakistani mobile number.')
    return value


def quote_promotion(code, phone, lines, subtotal, *, lock=False):
    code = (code or '').strip().upper()
    if not code:
        return None, Decimal('0.00')
    phone = normalize_phone(phone)
    qs = OnlinePromotion.objects.all()
    if lock:
        qs = qs.select_for_update()
    promo = qs.filter(code=code).first()
    if not promo or promo.is_flash:
        raise ValueError('Promo code is invalid, inactive or expired.')
    return _quote(promo, phone, lines, subtotal)


def _quote(promo, phone, lines, subtotal):
    now = timezone.now()
    if not promo or not promo.is_active or not promo.starts_at <= now < promo.ends_at:
        raise ValueError('Promo code is invalid, inactive or expired.')
    if subtotal < promo.minimum_subtotal:
        raise ValueError(f'Promo requires a minimum product subtotal of Rs {promo.minimum_subtotal:.2f}.')
    # Keep pending reservations until explicitly cancelled/expired: staff may confirm late.
    used = promo.orders.exclude(status__in=[OnlineOrder.CANCELLED, OnlineOrder.EXPIRED])
    if promo.total_limit is not None and used.count() >= promo.total_limit:
        raise ValueError('This promotion has reached its redemption limit.')
    customer_used = used.filter(customer_phone=phone)
    if promo.customer_limit_period != 'campaign':
        today = timezone.localdate(now)
        if promo.customer_limit_period == 'weekly':
            today -= timedelta(days=today.weekday())
        elif promo.customer_limit_period == 'monthly':
            today = today.replace(day=1)
        start = timezone.make_aware(datetime.combine(today, time.min), timezone.get_current_timezone())
        customer_used = customer_used.filter(created_at__gte=start)
    if phone and promo.per_customer_limit is not None and customer_used.count() >= promo.per_customer_limit:
        raise ValueError('You have reached the usage limit for this promo code.')
    delivered = (OnlineOrder.objects.filter(customer_phone=phone, status=OnlineOrder.DELIVERED).exists()
                 if promo.eligibility != 'all' else False)
    if promo.eligibility == 'new' and delivered:
        raise ValueError('This code is for first-time online customers only.')
    if promo.eligibility == 'returning' and not delivered:
        raise ValueError('This code is for returning online customers only.')
    if promo.eligibility == 'selected' and phone not in promo.allowed_phones.split(','):
        raise ValueError('This code is not available for this customer.')
    categories = set(promo.categories.values_list('code', flat=True))
    products = set(promo.products.values_list('pk', flat=True))
    eligible = sum((amount for product, amount in lines if (not categories and not products) or product.pk in products or product.category in categories), Decimal('0'))
    if eligible <= 0:
        raise ValueError('No products in this cart qualify for the promo.')
    discount = eligible * promo.discount_value / 100 if promo.discount_type == 'percent' else promo.discount_value
    discount = min(discount, eligible)
    if promo.maximum_discount is not None:
        discount = min(discount, promo.maximum_discount)
    discount = discount.quantize(Decimal('0.01'), rounding=ROUND_HALF_UP)
    if discount <= 0:
        raise ValueError('This promo does not produce a valid discount.')
    if promo.budget is not None and (used.aggregate(total=Sum('promo_discount'))['total'] or Decimal('0')) + discount > promo.budget:
        raise ValueError('This promotion has reached its discount budget.')
    return promo, discount
