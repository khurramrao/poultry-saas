"""Read-only grouped stock evaluation for RayNoor's single mixed retail cart.

The status is advisory until transaction-time revalidation. A combined pre-booking
only records a request. No inventory, cash, online order or POS invoice is changed.
"""
from collections import defaultdict
from decimal import Decimal

from api.models.online_shop import OnlineOffer
from api.services.egg_pos_mixed_sources import primary_id
from api.services.online_shop import free_available, cash


def inspect_cart(cart, *, lock=False):
    if not isinstance(cart, dict) or not cart or len(cart) > 20:
        return [], Decimal('0.00'), False, 'Choose products for your cart.'
    pairs = []
    try:
        for key, value in cart.items():
            offer_id, count = int(key), int(value)
            if offer_id <= 0 or count < 1 or count > 24:
                raise ValueError
            pairs.append((offer_id, count))
    except (ValueError, TypeError):
        return [], Decimal('0.00'), False, 'Your cart contains invalid quantities. Please review it.'
    if sum(count for _, count in pairs) > 60 or len({o for o, _ in pairs}) != len(pairs):
        return [], Decimal('0.00'), False, 'Please contact RayNoor for bulk orders.'
    offers_qs = OnlineOffer.objects.select_related('product').filter(
        pk__in=[offer_id for offer_id, _ in pairs], is_active=True, product__is_active=True,
    ).defer('photo_data')
    if lock:
        offers_qs = offers_qs.order_by('pk').select_for_update()
    offers = {offer.pk: offer for offer in offers_qs}
    if len(offers) != len(pairs):
        return [], Decimal('0.00'), False, 'One of your products is no longer offered. Please review your cart.'
    rows = []
    subtotal = Decimal('0.00')
    group_limits = {}
    for offer_id, count in pairs:
        offer = offers[offer_id]
        if offer.price_per_pack <= 0 or (offer.product.is_egg and offer.pack_size not in (6, 12, 30)) or (not offer.product.is_egg and offer.pack_size != 1):
            return [], Decimal('0.00'), False, 'One of your products has an invalid selling pack or price.'
        group = primary_id(offer.product_id)
        if group not in group_limits:
            group_limits[group] = free_available(group, lock=lock)
        amount = cash(offer.price_per_pack * count)
        rows.append(dict(offer=offer, count=count, amount=amount, group=group,
                         stock_units=offer.pack_size * count,
                         needs_prebooking=False, unavailable=False))
        subtotal += amount
    remaining = dict(group_limits)
    # Allocate currently available stock to non-prebookable products first.
    # This is display logic, NOT a hold: it prevents a prebookable item from
    # accidentally forcing an in-stock-only item into an impossible checkout.
    for row in sorted(rows, key=lambda r: bool(r['offer'].prebooking_enabled)):
        required = row['stock_units']
        group = row['group']
        if required <= remaining[group]:
            remaining[group] -= required
        elif row['offer'].prebooking_enabled:
            row['needs_prebooking'] = True
        else:
            row['unavailable'] = True
    mixed = any(r['needs_prebooking'] for r in rows)
    bad = any(r['unavailable'] for r in rows)
    if mixed and len(rows) > 5:
        return rows, cash(subtotal), mixed, ('Combined pre-booking currently supports up to five different product packs. '
               'Please remove some items or contact RayNoor for a larger order.')
    error = ('One or more packs cannot be fulfilled and do not accept pre-bookings. '
             'Remove them or reduce the quantity.') if bad else ''
    return rows, cash(subtotal), mixed, error
