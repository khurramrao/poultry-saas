"""FIFO packaging and bulk ingredient receipts -> finished retail POS lots.

No invoice or revenue created by packing. Materials are assets until packed,
then form the landed COGS of the finished-goods FIFO lot.
"""
from collections import defaultdict
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from uuid import UUID

from django.db import transaction
from django.db.models import Sum
from django.utils import timezone

from api.models.egg_pos import EggPOSInventoryLot, EggPOSProduct, EggPOSSupplier
from api.models.retail_packaging import (
    RetailInputMaterial, RetailInputLot, RetailPackingRecipe,
    RetailPackingRecipeLine, RetailPackingRun, RetailPackingConsumption, RetailStockUsageAllocation,
)
from api.services.accounting import line, post_entry, money, normal_account_balance
from api.models.accounting import JournalEntry

COST_PRECISION = Decimal('0.000001')
QTY_PRECISION = Decimal('0.001')
ZERO = Decimal('0')


def positive(value, label, *, precision=QTY_PRECISION):
    try:
        amount = Decimal(str(value)).quantize(precision, rounding=ROUND_HALF_UP)
    except (TypeError, ValueError, InvalidOperation):
        raise ValueError(f'{label} must be a valid positive number.')
    if not amount.is_finite() or amount <= 0 or amount > Decimal('999999999'):
        raise ValueError(f'{label} must be a valid positive number.')
    return amount


def parse_date(raw, label):
    from datetime import date
    try:
        result = date.fromisoformat(str(raw))
    except (TypeError, ValueError):
        raise ValueError(f'Enter a valid {label}.')
    if result > timezone.localdate():
        raise ValueError(f'{label.title()} cannot be in the future.')
    return result


def validate_quantity(material, qty):
    if material.unit == 'each' and qty != qty.to_integral_value():
        raise ValueError(f'{material.name} must be counted in whole pieces/sets.')


def input_lot_consumption_cost(lot, quantity):
    """Use FIFO unit cost; on final depletion absorb the exact remaining cents.

    Caller must hold the lot lock. Include previous packing and non-sale usage
    postings (excluding reversed usages) so the lot cannot leave rounding value
    in the ledger when its physical quantity reaches zero.
    """
    # Retain original consumption records for audit, but exclude reversed runs
    # from the live FIFO book value. The reversal journal is the durable marker.
    reversed_ids = JournalEntry.objects.filter(
        source_type='rn_packing_run_reverse', source_id__isnull=False,
    ).values('source_id')
    packed = lot.packing_consumptions.exclude(run_id__in=reversed_ids).aggregate(total=Sum('cost'))['total'] or ZERO
    used = RetailStockUsageAllocation.objects.filter(material_lot=lot, usage__reversed_at__isnull=True).aggregate(total=Sum('cost'))['total'] or ZERO
    remaining_value = money(lot.total_cost - packed - used)
    if remaining_value < 0:
        raise ValueError(f'Material receipt MAT-{lot.pk} has a negative remaining book value. Reconcile it before using more stock.')
    if quantity == lot.quantity_remaining:
        return remaining_value
    return min(remaining_value, money(quantity * lot.unit_cost))


@transaction.atomic
def receive_input(*, material_id, supplier_id, quantity, unit_cost, payment_method,
                  received_date, token, user, reference='', notes='', expiry_date=None, total_cost=None):
    """Immutable material FIFO receipt, fully journaled, with duplicate protection."""
    token = UUID(str(token))
    existing = RetailInputLot.objects.filter(token=token).first()
    if existing:
        return existing, False
    material = RetailInputMaterial.objects.select_for_update().get(pk=material_id, is_active=True)
    supplier = EggPOSSupplier.objects.select_for_update().get(pk=supplier_id, is_active=True)
    quantity = positive(quantity, 'Quantity')
    validate_quantity(material, quantity)
    if total_cost not in (None, ''):
        requested = positive(total_cost, 'Total receipt cost', precision=Decimal('0.01'))
        unit_cost = requested / quantity
    else:
        requested = None
    unit_cost = positive(unit_cost, 'Cost per material unit', precision=COST_PRECISION)
    if payment_method not in dict(RetailInputLot.METHOD_CHOICES):
        raise ValueError('Select an appropriate payment method.')
    total = money(quantity * unit_cost)
    if requested is not None and total != requested:
        raise ValueError("Total cannot be represented at six-decimal unit-cost precision. No receipt posted.")
    if total <= 0:
        raise ValueError('Total receipt cost must be at least Rs 0.01.')
    date = parse_date(received_date, 'receipt date')
    if expiry_date and expiry_date < date:
        raise ValueError('Expiry date cannot precede receipt date.')

    payment_code = {'cash': '1000', 'bank': '1010', 'payable': '2000'}[payment_method]
    if payment_code in ('1000', '1010'):
        from api.models.accounting import ChartOfAccount
        # Lock the cash/bank account against another concurrent material receipt.
        ChartOfAccount.objects.select_for_update().filter(code=payment_code).first()
        if normal_account_balance(payment_code) < total:
            raise ValueError('Insufficient company cash/bank balance. Record funding or use supplier payable.')

    receipt = RetailInputLot.objects.create(
        token=token, material=material, supplier=supplier, received_date=date,
        expiry_date=expiry_date, quantity_received=quantity, quantity_remaining=quantity,
        unit_cost=unit_cost, total_cost=total, payment_method=payment_method,
        reference=reference[:120], notes=notes[:500], created_by=user,
    )
    asset_code = '1210' if material.kind == RetailInputMaterial.PACKAGING else '1220'
    party = {'party_type': 'supplier', 'party_id': supplier.pk, 'party_name': supplier.name}
    post_entry(
        source_key=f'rn:material_receipt:{receipt.pk}', entry_date=date,
        reference=reference[:120] or f'MAT-{receipt.pk:06d}',
        memo=f'Material receipt: {material.name}', source_type='rn_material_receipt',
        source_id=receipt.pk, created_by=user,
        lines=[
            line(asset_code, debit=total, description=f'FIFO {material.code} · {quantity} {material.unit}'),
            line(payment_code, credit=total, description='Material supplier invoice / settlement',
                 **(party if payment_code == '2000' else {})),
        ],
    )
    return receipt, True



@transaction.atomic
def reverse_input_receipt(*, receipt_id, user, reason):
    """Void an erroneous, completely unused receipt; preserve original journal and audit."""
    from api.models.accounting import JournalEntry
    if not user.is_active or not (user.is_staff or user.is_superuser):
        raise ValueError('Only administrators may reverse material receipts.')
    reason = (reason or '').strip()
    if len(reason) < 12 or len(reason) > 500:
        raise ValueError('Enter a correction reason of 12–500 characters.')
    original = RetailInputLot.objects.get(pk=receipt_id)
    supplier = EggPOSSupplier.objects.select_for_update().get(pk=original.supplier_id)
    receipt = RetailInputLot.objects.select_for_update().get(pk=receipt_id)
    if receipt.reversed_at:
        raise ValueError('Receipt already reversed.')
    if receipt.quantity_remaining != receipt.quantity_received or receipt.packing_consumptions.exists():
        raise ValueError('Receipt has been consumed. Reverse dependent production first; no changes made.')
    if receipt.supplier_payments.exists():
        raise ValueError('Receipt has allocated supplier payments. Resolve those payments first.')
    if receipt.payment_method == 'payable':
        if supplier.payments.filter(purchase__isnull=True, material_purchase__isnull=True, payment_date__gte=receipt.received_date).exists():
            raise ValueError('Supplier has later or same-day unallocated payments. Reconcile them before reversal.')
        if normal_account_balance('2000', party_type='supplier', party_id=supplier.pk) < receipt.total_cost:
            raise ValueError('Supplier payable is insufficient for reversal. Reconcile payments first.')
    entry = JournalEntry.objects.get(source_key=f'rn:material_receipt:{receipt.pk}')
    original_lines = list(entry.lines.select_related('account'))
    if entry.total_debit != receipt.total_cost or entry.total_credit != receipt.total_cost or len(original_lines) != 2:
        raise ValueError('Original journal does not reconcile. No changes made.')
    post_entry(source_key=f'rn:material_receipt_reverse:{receipt.pk}',
               entry_date=receipt.received_date, reference=f'MAT-VOID-{receipt.pk:06d}',
               memo=f'Correction of material receipt #{receipt.pk}: {reason}',
               source_type='rn_material_receipt_reverse', source_id=receipt.pk, created_by=user,
               lines=[line(row.account.code, debit=row.credit, credit=row.debit,
                           description=f'Reversal: {row.description}', party_type=row.party_type,
                           party_id=row.party_id, party_name=row.party_name) for row in original_lines])
    receipt.quantity_remaining = ZERO
    receipt.reversed_at = timezone.now()
    receipt.reversed_by = user
    receipt.reversal_reason = reason
    receipt.save(update_fields=['quantity_remaining', 'reversed_at', 'reversed_by', 'reversal_reason'])
    return receipt

@transaction.atomic
def set_product_packaging(*, product_id, container_material_id=None, label_material_id=None):
    """Save one shared container and optional label per retail SKU.

    Both component lines count exactly ONE piece. Linking never consumes inventory.
    Previous batches and receipt lots remain untouched.
    """
    product = EggPOSProduct.objects.select_for_update().get(pk=product_id)
    if product.category == 'egg':
        raise ValueError('Use the egg packing workflow for egg products.')

    def chosen(material_id, role, label):
        if not material_id:
            return None
        material = RetailInputMaterial.objects.get(pk=material_id, is_active=True)
        if (material.kind != RetailInputMaterial.PACKAGING or material.unit != 'each'
                or material.packaging_role != role):
            raise ValueError(f'Select a valid {label} material recorded as packaging / pieces.')
        return material

    container = chosen(container_material_id, RetailInputMaterial.CONTAINER, 'jar/pouch')
    label = chosen(label_material_id, RetailInputMaterial.LABEL, 'label/sticker')
    if container and label and container.pk == label.pk:
        raise ValueError('The jar/pouch and label must be different material SKUs.')

    recipe = RetailPackingRecipe.objects.select_for_update().filter(product=product).first()
    if recipe is None:
        if not container and not label:
            return None  # Already packed: do not create an empty packing recipe.
        recipe = RetailPackingRecipe.objects.create(product=product)

    previous_ids = {recipe.primary_packaging_material_id, recipe.primary_label_material_id}
    new_ids = {container.pk if container else None, label.pk if label else None}
    for obsolete_id in previous_ids - new_ids - {None}:
        RetailPackingRecipeLine.objects.filter(recipe=recipe, material_id=obsolete_id).delete()
    for material in (container, label):
        if material:
            RetailPackingRecipeLine.objects.update_or_create(
                recipe=recipe, material=material,
                defaults={'qty_per_unit': Decimal('1.000')},
            )
    recipe.primary_packaging_material = container
    recipe.primary_label_material = label
    recipe.save(update_fields=['primary_packaging_material', 'primary_label_material', 'updated_at'])
    return recipe


@transaction.atomic
def set_product_container(*, product_id, material_id):
    """Backward-compatible jar change: preserve any linked label."""
    recipe = RetailPackingRecipe.objects.filter(product_id=product_id).first()
    return set_product_packaging(
        product_id=product_id, container_material_id=material_id,
        label_material_id=recipe.primary_label_material_id if recipe else None,
    )


@transaction.atomic
def save_recipe_line(*, product_id, material_id, per_unit, user):
    product = EggPOSProduct.objects.select_for_update().get(pk=product_id, is_active=True)
    if product.category == 'egg':
        raise ValueError('Egg packing requires egg-to-pack allocation; use the existing egg POS instead.')
    material = RetailInputMaterial.objects.get(pk=material_id, is_active=True)
    per_unit = positive(per_unit, 'Quantity per finished product')
    if (RetailPackingRecipe.objects.filter(product=product).filter(
            primary_packaging_material=material).exists()
            or RetailPackingRecipe.objects.filter(product=product, primary_label_material=material).exists()):
        if per_unit != Decimal('1.000'):
            raise ValueError('An assigned jar/pouch or label must be exactly one complete piece per product.')
    validate_quantity(material, per_unit)
    recipe, _ = RetailPackingRecipe.objects.get_or_create(product=product)
    result, _ = RetailPackingRecipeLine.objects.update_or_create(
        recipe=recipe, material=material, defaults={'qty_per_unit': per_unit}
    )
    return result


@transaction.atomic
def remove_recipe_line(*, line_id):
    obj = RetailPackingRecipeLine.objects.select_for_update().get(pk=line_id)
    if obj.material_id in (obj.recipe.primary_packaging_material_id, obj.recipe.primary_label_material_id):
        raise ValueError('Change assigned jar/pouch or label from Product Master, not the recipe form.')
    obj.delete()


@transaction.atomic
def pack_finished_goods(*, product_id, quantity, packed_date, token, user, notes='', finished_expiry_date=None, normal_losses=None, allow_unpacked=False):
    """Single atomic FIFO conversion. No separate stock sale, cash movement or COGS."""
    token = UUID(str(token))
    previous = RetailPackingRun.objects.filter(token=token).first()
    if previous:
        return previous, False
    try:
        qty = int(str(quantity))
    except (TypeError, ValueError):
        raise ValueError('Enter a whole quantity of finished units.')
    if qty < 1 or qty > 100000 or str(quantity).strip() != str(qty):
        raise ValueError('Enter a whole quantity between 1 and 100,000.')
    date = parse_date(packed_date, 'packing date')
    if finished_expiry_date and finished_expiry_date < date:
        raise ValueError('Finished product expiry cannot precede its packing date.')
    recipe = RetailPackingRecipe.objects.select_related('product').select_for_update().get(product_id=product_id, is_active=True)
    if recipe.product.category == 'egg':
        raise ValueError('Egg packs need a separate egg quantity allocation workflow.')
    component_lines = list(recipe.lines.select_related('material').order_by('material_id'))
    if not component_lines:
        raise ValueError('Save the product packaging recipe before packing.')
    if not any(r.material.kind == RetailInputMaterial.INGREDIENT for r in component_lines):
        raise ValueError('Add bulk product contents to the recipe. Packaging alone cannot create finished stock.')
    has_packaging = any(r.material.kind == RetailInputMaterial.PACKAGING for r in component_lines)
    if not has_packaging:
        if allow_unpacked is not True:
            raise ValueError('Add at least one packaging material to the recipe, or confirm Produce without packaging or label.')
        if recipe.primary_packaging_material_id or recipe.primary_label_material_id:
            raise ValueError('Assigned packaging or label is missing from the recipe. Correct Product Master before posting.')
    elif allow_unpacked:
        raise ValueError('This recipe includes packaging. It must be consumed; do not select unpackaged production.')

    # Losses are additional measured quantities for the whole run, never per unit.
    losses = normal_losses or {}
    allowed = {str(c.material_id) for c in component_lines
               if c.material.kind == RetailInputMaterial.INGREDIENT}
    if any(str(k) not in allowed for k in losses):
        raise ValueError('Packing loss must belong to an ingredient in the selected recipe.')
    normalized = {}
    for key, raw in losses.items():
        if raw in ('', None):
            continue
        try:
            amount = Decimal(str(raw))
            if (not amount.is_finite() or amount < 0 or amount > Decimal('999999999')
                    or amount != amount.quantize(QTY_PRECISION)):
                raise ValueError('Enter nonnegative loss with at most three decimal places.')
        except (InvalidOperation, TypeError):
            raise ValueError('Enter a valid normal packing loss.')
        normalized[str(key)] = amount
    usage = []
    picks = []
    by_asset = defaultdict(lambda: Decimal('0.00'))
    for component in component_lines:
        material = component.material
        nominal = component.qty_per_unit * qty
        loss = normalized.get(str(material.pk), ZERO)
        required = nominal + loss
        if loss and not notes.strip():
            raise ValueError('Enter a production note explaining measured normal loss.')
        usage.append({'material_id': material.pk, 'material': material.name,
                      'unit': material.unit, 'recipe_quantity': str(nominal),
                      'normal_loss': str(loss), 'consumed': str(required)})
        validate_quantity(material, required)
        if not material.is_active:
            raise ValueError(f'{material.name} is inactive.')
        remaining = required
        candidate_lots = RetailInputLot.objects.select_for_update().filter(
            material=material, quantity_remaining__gt=0, received_date__lte=date,
        ).order_by('received_date', 'id')
        for lot in candidate_lots:
            if lot.expiry_date and lot.expiry_date < date:
                continue
            take = min(remaining, lot.quantity_remaining)
            if take <= 0:
                continue
            used_cost = input_lot_consumption_cost(lot, take)
            picks.append((lot, take, used_cost))
            remaining -= take
            if remaining <= 0:
                break
        if remaining > 0:
            raise ValueError(f'Not enough {material.name}: need {required} {material.unit}; shortage {remaining}.')

    total = Decimal('0.00')
    for lot, take, used_cost in picks:
        lot.quantity_remaining -= take
        lot.save(update_fields=['quantity_remaining'])
        code = '1210' if lot.material.kind == RetailInputMaterial.PACKAGING else '1220'
        by_asset[code] += used_cost
        total += used_cost
    total = money(total)
    if total <= 0:
        raise ValueError('Packed product cost must be positive.')
    unit_cost = (total / qty).quantize(COST_PRECISION, rounding=ROUND_HALF_UP)
    # A new FIFO stock lot: no supplier invoice, because inputs were already purchased.
    finished_lot = EggPOSInventoryLot.objects.create(
        product=recipe.product, source_type='packing',
        lot_code=f'RNPACK-{token.hex[:24]}', received_date=date,
        expiry_date=finished_expiry_date, quantity_received=qty, quantity_remaining=qty,
        unit_cost=unit_cost, notes=f'RayNoor packed batch, content + packaging · {notes[:120]}',
    )
    run = RetailPackingRun.objects.create(
        token=token, recipe=recipe, product=recipe.product, packed_date=date,
        quantity=qty, total_cost=total, unit_cost=unit_cost, finished_lot=finished_lot,
        notes=notes[:500], created_by=user, material_usage=usage,
    )
    RetailPackingConsumption.objects.bulk_create([
        RetailPackingConsumption(run=run, source_lot=lot, quantity_used=take, cost=cost)
        for lot, take, cost in picks
    ])
    post_entry(
        source_key=f'rn:packing_run:{run.pk}', entry_date=date,
        reference=f'PACK-{run.pk:06d}', memo=f'Packed {qty} × {recipe.product.name}',
        source_type='rn_packing_run', source_id=run.pk, created_by=user,
        lines=[
            line('1200', debit=total, description=f'Finished retail goods: {recipe.product.sku}'),
            *[line(code, credit=money(value), description='Raw/packaging material consumed') for code, value in sorted(by_asset.items())],
        ],
    )
    return run, True


@transaction.atomic
def reverse_packing_run(*, run_id, user, reason):
    """Correct a wholly unused erroneous production run, never a physical loss."""
    if not user.is_active or not (user.is_staff or user.is_superuser):
        raise ValueError('Only administrators may reverse production.')
    reason = (reason or '').strip()
    if not 12 <= len(reason) <= 200:
        raise ValueError('Enter a correction reason of 12–200 characters.')
    run = RetailPackingRun.objects.select_for_update().get(pk=run_id)
    key = f'rn:packing_run_reverse:{run.pk}'
    if JournalEntry.objects.filter(source_key=key).exists():
        raise ValueError('This production batch is already reversed.')
    from api.services.egg_pos_mixed_sources import source_ids, primary_id, packed_source_reserved
    from api.services.online_shop import reserved_quantity
    group = primary_id(run.product_id)
    group_ids = source_ids(group)
    # Lock the same product/lot inventory used by stock usage and online checkout.
    list(EggPOSProduct.objects.select_for_update().filter(pk__in=group_ids).order_by('pk'))
    all_lots = list(EggPOSInventoryLot.objects.select_for_update().filter(
        product_id__in=group_ids).order_by('pk'))
    lot = next((x for x in all_lots if x.pk == run.finished_lot_id), None)
    if (lot is None or lot.product_id != run.product_id or lot.source_type != 'packing'
            or lot.quantity_received != run.quantity or lot.quantity_remaining != run.quantity
            or lot.sale_allocations.exists() or lot.writeoffs.exists()
            or lot.stock_usage_allocations.exists()):
        raise ValueError('Batch is not entirely unused. Sales, usage, write-offs or partial consumption must be resolved first.')
    today = timezone.localdate()
    def sellable(x):
        return x.received_date <= today and (not x.expiry_date or x.expiry_date >= today)
    if sellable(lot):
        other_group = sum(x.quantity_remaining for x in all_lots if x.pk != lot.pk and sellable(x))
        other_source = sum(x.quantity_remaining for x in all_lots if x.pk != lot.pk and x.product_id == run.product_id and sellable(x))
        if other_group < reserved_quantity(group) or other_source < packed_source_reserved(run.product_id):
            raise ValueError('Stock is reserved for an online customer. Resolve the reservation first.')
    consumptions = list(run.consumptions.order_by('source_lot_id'))
    if not consumptions or sum((x.cost for x in consumptions), ZERO) != run.total_cost:
        raise ValueError('Original material cost does not reconcile. No changes made.')
    qty_by_lot = defaultdict(lambda: ZERO)
    cost_by_lot = defaultdict(lambda: ZERO)
    for item in consumptions:
        if item.quantity_used <= 0 or item.cost < 0:
            raise ValueError('Invalid original material allocation. No changes made.')
        qty_by_lot[item.source_lot_id] += item.quantity_used
        cost_by_lot[item.source_lot_id] += item.cost
    source_lots = list(RetailInputLot.objects.select_for_update().filter(pk__in=qty_by_lot).order_by('pk'))
    if len(source_lots) != len(qty_by_lot):
        raise ValueError('Original source receipt missing. No changes made.')
    original = JournalEntry.objects.get(source_key=f'rn:packing_run:{run.pk}')
    original_lines = list(original.lines.select_related('account'))
    expected = defaultdict(lambda: ZERO)
    for source in source_lots:
        if source.reversed_at or source.quantity_remaining + qty_by_lot[source.pk] > source.quantity_received:
            raise ValueError('Cannot restore the original material receipt. No changes made.')
        code = '1210' if source.material.kind == RetailInputMaterial.PACKAGING else '1220'
        expected[code] += cost_by_lot[source.pk]
    expected = {code: value for code, value in expected.items() if value != ZERO}
    if (original.entry_date != run.packed_date or original.total_debit != run.total_cost
            or original.total_credit != run.total_cost or run.total_cost <= 0
            or len(original_lines) != len(expected) + 1
            or any((r.account.code == '1200' and (r.debit != run.total_cost or r.credit != ZERO))
                   or (r.account.code != '1200' and (r.debit != ZERO or r.credit != expected.get(r.account.code)))
                   for r in original_lines)
            or {r.account.code for r in original_lines} != {'1200', *expected}):
        raise ValueError('Original production journal does not reconcile. No changes made.')
    # Exactly undo the original accounting transfer; no new purchase, sale or expense.
    post_entry(source_key=key, entry_date=original.entry_date,
               reference=f'PACK-REV-{run.pk:06d}',
               memo=f'Production correction #{run.pk}: {reason}',
               source_type='rn_packing_run_reverse', source_id=run.pk, created_by=user,
               lines=[line(r.account.code, debit=r.credit, credit=r.debit,
                           description=f'Reversal: {r.description}', party_type=r.party_type,
                           party_id=r.party_id, party_name=r.party_name) for r in original_lines])
    for source in source_lots:
        source.quantity_remaining += qty_by_lot[source.pk]
        source.save(update_fields=['quantity_remaining'])
    lot.quantity_remaining = 0
    lot.save(update_fields=['quantity_remaining'])
    return run
