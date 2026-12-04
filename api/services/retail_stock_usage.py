"""Audited non-sale consumption; no new cash payment, sale or production run."""
from decimal import Decimal, InvalidOperation
from uuid import UUID
from django.db import transaction
from django.utils import timezone
from api.models.egg_pos import EggPOSProduct, EggPOSInventoryLot
from api.models.retail_packaging import (RetailInputMaterial, RetailInputLot,
    RetailStockUsage, RetailStockUsageAllocation)
from api.services.retail_packaging import parse_date, validate_quantity, input_lot_consumption_cost
from api.services.accounting import line, money, post_entry

DEBIT_CODES = {
    'sadaqah': '6400',
    'donation': '6410',
    'zakat': '6420',
    'personal_sadaqah': '3000',
    'personal_donation': '3000',
    'personal_zakat': '3000',
'sampling':'6366', 'promotion':'6366', 'quality':'6367',
               'development':'6368', 'damage':'6150', 'expired':'6150',
               'internal':'6380', 'drawings':'3000'}


def _admin(user):
    if not user or not user.is_active or not (user.is_staff or user.is_superuser):
        raise ValueError('Only an administrator may post or reverse stock usage.')


def _quantity(value):
    try:
        qty = Decimal(str(value))
        if not qty.is_finite() or qty <= 0 or qty > Decimal('999999999') or qty != qty.quantize(Decimal('0.001')):
            raise ValueError('Enter a positive quantity with at most three decimal places.')
        return qty
    except (InvalidOperation, TypeError):
        raise ValueError('Enter a valid quantity.')


def _journal(obj, user, reverse=False):
    debit, credit = (obj.credit_code, obj.debit_code) if reverse else (obj.debit_code, obj.credit_code)
    # A correction reverses the original accounting date, not a real return of samples.
    post_entry(source_key=f'rn:stock_usage:{"reverse:" if reverse else ""}{obj.pk}',
               entry_date=obj.usage_date, reference=f'USE-{obj.pk:06d}'+('-REV' if reverse else ''),
               memo=('Correction: ' if reverse else '')+obj.get_purpose_display(),
               source_type='rn_stock_usage_reverse' if reverse else 'rn_stock_usage',
               source_id=obj.pk, created_by=user,
               lines=[line(debit, debit=obj.total_cost), line(credit, credit=obj.total_cost)])


@transaction.atomic
def record_stock_usage(*, stock_type, stock_id, quantity, usage_date, purpose, notes, token, user):
    _admin(user)
    token = UUID(str(token))
    if RetailStockUsage.objects.filter(token=token).exists():
        raise ValueError('This stock usage was already submitted. Nothing was deducted again.')
    if purpose not in DEBIT_CODES:
        raise ValueError('Choose a valid stock usage purpose.')
    notes = (notes or '').strip()
    if not notes or len(notes) > 500:
        raise ValueError('Enter a usage description (up to 500 characters).')
    qty = _quantity(quantity)
    date = parse_date(usage_date, 'usage date')
    today = timezone.localdate()
    def eligible(lot):
        if lot.received_date > date:
            return False
        expired = bool(lot.expiry_date and lot.expiry_date < date)
        if purpose == 'expired':
            return expired
        if purpose == 'damage':
            return True
        return not expired
    material = product = None
    if stock_type == 'material':
        material = RetailInputMaterial.objects.select_for_update().get(pk=stock_id)
        if not material.is_active and purpose not in ('damage', 'expired'):
            raise ValueError('Inactive material may only be disposed of as damaged or expired stock.')
        validate_quantity(material, qty)
        unit = material.unit
        asset = '1210' if material.kind == RetailInputMaterial.PACKAGING else '1220'
        lots = list(RetailInputLot.objects.select_for_update().filter(material=material, reversed_at__isnull=True, quantity_remaining__gt=0).order_by('received_date','id'))
    elif stock_type == 'finished':
        from api.services.egg_pos_mixed_sources import source_ids, primary_id, packed_source_reserved
        from api.services.online_shop import reserved_quantity
        product = EggPOSProduct.objects.select_for_update().get(pk=stock_id)
        if not product.is_active and purpose not in ('damage','expired'):
            raise ValueError('Inactive product may only be disposed of as damaged or expired stock.')
        if product.category == 'egg':
            raise ValueError('Egg stock is not supported by this first stock-usage release.')
        if qty != qty.to_integral_value():
            raise ValueError('Finished products must be counted in whole units.')
        unit, asset = 'each', '1200'
        group = primary_id(product.pk)
        all_lots = list(EggPOSInventoryLot.objects.select_for_update().filter(product_id__in=source_ids(group), quantity_remaining__gt=0).order_by('id'))
        lots = sorted((lot for lot in all_lots if lot.product_id == product.pk), key=lambda x:(x.received_date,x.pk))
    else:
        raise ValueError('Choose material or finished stock.')
    remaining = qty
    picks = []
    for lot in lots:
        if not eligible(lot):
            continue
        take = min(remaining, Decimal(lot.quantity_remaining))
        if stock_type == 'finished' and lot.source_type != 'packing':
            raise ValueError('This release supports RayNoor-packed finished stock only; an older purchased lot must not be bypassed.')
        cost = input_lot_consumption_cost(lot, take) if material else money(take * lot.unit_cost)
        picks.append((lot, take, cost))
        remaining -= take
        if remaining == 0:
            break
    if remaining > 0:
        raise ValueError(f'Insufficient eligible stock. Short by {remaining} {unit}.')
    if stock_type == 'finished':
        def sellable(lot):
            return lot.received_date <= today and (not lot.expiry_date or lot.expiry_date >= today)
        taken = sum(take for lot,take,cost in picks if sellable(lot))
        if taken:
            group_available = sum(l.quantity_remaining for l in all_lots if sellable(l))
            source_available = sum(l.quantity_remaining for l in lots if sellable(l))
            if group_available-taken < reserved_quantity(group) or source_available-taken < packed_source_reserved(product.pk):
                raise ValueError('Stock is reserved for online customers. Reduce the usage quantity.')
    total = money(sum(cost for lot,take,cost in picks))
    # Create the unique token record before modifying stock; a concurrent duplicate rolls back.
    obj = RetailStockUsage.objects.create(token=token, material=material, product=product,
        usage_date=date, purpose=purpose, quantity=qty, unit=unit, total_cost=total,
        debit_code=DEBIT_CODES[purpose], credit_code=asset, notes=notes, created_by=user)
    for lot,take,cost in picks:
        lot.quantity_remaining -= take if material else int(take)
        lot.save(update_fields=['quantity_remaining'])
        RetailStockUsageAllocation.objects.create(usage=obj, material_lot=lot if material else None,
            finished_lot=lot if product else None, quantity=take, cost=cost)
    _journal(obj, user)
    return obj


@transaction.atomic
def reverse_stock_usage(*, usage_id, reason, user):
    _admin(user)
    reason = (reason or '').strip()
    if not 12 <= len(reason) <= 500:
        raise ValueError('Enter a correction reason of 12–500 characters.')
    obj = RetailStockUsage.objects.select_for_update().get(pk=usage_id)
    if obj.reversed_at:
        raise ValueError('This stock usage is already reversed.')
    if obj.total_cost > 0:
        from api.models.accounting import JournalEntry
        entry = JournalEntry.objects.get(source_key=f'rn:stock_usage:{obj.pk}')
        expected = sorted([(obj.debit_code, obj.total_cost, Decimal('0.00')), (obj.credit_code, Decimal('0.00'), obj.total_cost)])
        actual = sorted(entry.lines.values_list('account__code','debit','credit'))
        if actual != expected or entry.entry_date != obj.usage_date:
            raise ValueError('Original accounting entry does not reconcile. No stock restored.')
    allocations = list(obj.allocations.order_by('material_lot_id','finished_lot_id'))
    if not allocations or sum(a.quantity for a in allocations) != obj.quantity or money(sum(a.cost for a in allocations)) != obj.total_cost:
        raise ValueError('Usage allocations do not reconcile; no changes made.')
    for a in allocations:
        if a.material_lot_id:
            lot = RetailInputLot.objects.select_for_update().get(pk=a.material_lot_id)
            if lot.reversed_at:
                raise ValueError('Source receipt was reversed. No stock restored.')
            take = a.quantity
        else:
            lot = EggPOSInventoryLot.objects.select_for_update().get(pk=a.finished_lot_id)
            take = int(a.quantity)
        if lot.quantity_remaining + take > lot.quantity_received:
            raise ValueError('Cannot restore more than the source lot received.')
        lot.quantity_remaining += take
        lot.save(update_fields=['quantity_remaining'])
    obj.reversed_at = timezone.now()
    obj.reversed_by = user
    obj.reversal_reason = reason
    obj.save(update_fields=['reversed_at','reversed_by','reversal_reason'])
    _journal(obj,user,reverse=True)
    return obj
