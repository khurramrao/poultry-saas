"""Restricted RayNoor Retail POS packaging/ingredients/packing screens."""
from datetime import date
from decimal import Decimal
from uuid import uuid4

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.db.models import Sum
from django.http import HttpResponseForbidden
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from api.models.egg_pos import EggPOSProduct, EggPOSSupplier
from api.models.retail_packaging import (
    RetailInputMaterial, RetailInputLot, RetailPackingRecipe,
    RetailPackingRecipeLine, RetailPackingRun,
)
from api.services.egg_pos import can_manage
from api.services.retail_packaging import (
    receive_input, save_recipe_line, remove_recipe_line, pack_finished_goods,
    positive, reverse_input_receipt,
)


def _authorized(user):
    return user.is_authenticated and (user.is_superuser or (user.is_staff and can_manage(user)))


@login_required
@require_http_methods(['GET', 'POST'])
def packing_dashboard(request):
    if not _authorized(request.user):
        return HttpResponseForbidden('Only RayNoor Retail POS administrators may change materials or packing.')
    if request.method == 'POST':
        try:
            if not request.user.check_password(request.POST.get('admin_password', '')):
                raise ValueError('Your admin password is incorrect.')
            action = request.POST.get('action')
            if action == 'material':
                code = (request.POST.get('code') or '').strip().upper()
                name = (request.POST.get('name') or '').strip()
                kind = request.POST.get('kind')
                unit = request.POST.get('unit')
                if not code or not name or len(code) > 45 or len(name) > 160:
                    raise ValueError('Enter a valid material code and name.')
                if not all(x.isalnum() or x in '-_' for x in code):
                    raise ValueError('Codes can contain letters, digits, dashes and underscores.')
                if kind not in dict(RetailInputMaterial.KIND_CHOICES):
                    raise ValueError('Select packaging or bulk ingredient.')
                role = (request.POST.get('packaging_role') or 'container').strip()
                if role not in dict(RetailInputMaterial.PACKAGING_ROLE_CHOICES):
                    raise ValueError('Choose Jar / Pouch or Label / Sticker.')
                if unit not in dict(RetailInputMaterial.UNIT_CHOICES):
                    raise ValueError('Choose pieces, grams or millilitres.')
                if kind == RetailInputMaterial.PACKAGING and unit != 'each':
                    raise ValueError('Jars, pouches and labels must be counted as complete pieces/sets.')
                threshold = Decimal(request.POST.get('low_stock_at') or '0')
                if not threshold.is_finite() or threshold < 0:
                    raise ValueError('Low stock must not be negative.')
                if unit == 'each' and threshold != threshold.to_integral_value():
                    raise ValueError('Piece-based low-stock levels must be whole numbers.')
                obj = RetailInputMaterial.objects.create(
                    code=code, name=name, kind=kind, packaging_role=role, unit=unit,
                    low_stock_at=threshold,
                    notes=(request.POST.get('notes') or '')[:500],
                )
                messages.success(request, f'Created material {obj.code}. For jar + cap, record ONE combined set.')
            elif action == 'material_role':
                material = RetailInputMaterial.objects.get(pk=int(request.POST.get('material_id')))
                new_role = (request.POST.get('packaging_role') or '').strip()
                if (material.kind != RetailInputMaterial.PACKAGING or material.unit != 'each'
                        or new_role not in dict(RetailInputMaterial.PACKAGING_ROLE_CHOICES)):
                    raise ValueError('Only packaging counted as pieces can be categorized as jar/pouch or label.')
                if new_role == RetailInputMaterial.LABEL and material.primary_container_recipes.exists():
                    raise ValueError('This item is currently assigned as a jar/pouch. Unlink it from products first.')
                if new_role == RetailInputMaterial.CONTAINER and material.primary_label_recipes.exists():
                    raise ValueError('This item is currently assigned as a label. Unlink it from products first.')
                material.packaging_role = new_role
                material.save(update_fields=['packaging_role'])
                messages.success(request, f'{material.name} set as {material.get_packaging_role_display()}. Existing material lots are unchanged.')
            elif action == 'receipt':
                if request.POST.get('cost_mode') == 'total' and not (request.POST.get('total_cost') or '').strip():
                    raise ValueError('Enter the total purchase cost.')
                expiry = (request.POST.get('expiry_date') or '').strip()
                if expiry:
                    expiry = date.fromisoformat(expiry)
                obj, created = receive_input(
                    material_id=int(request.POST.get('material_id')),
                    supplier_id=int(request.POST.get('supplier_id')),
                    quantity=request.POST.get('quantity'), unit_cost=request.POST.get('unit_cost'),
                    total_cost=request.POST.get('total_cost') if request.POST.get('cost_mode') == 'total' else None,
                    payment_method=request.POST.get('payment_method'),
                    received_date=request.POST.get('received_date'),
                    expiry_date=expiry, token=request.POST.get('token'), user=request.user,
                    reference=(request.POST.get('vendor_invoice_ref') or request.POST.get('reference') or '').strip(),
                    notes=(request.POST.get('notes') or '').strip(),
                )
                messages.success(request, f'{"Recorded" if created else "Already recorded"} material receipt #{obj.pk}. This is inventory, not an expense.')
            elif action == 'reverse_receipt':
                from api.views.egg_pos import _verify_invoice_admin_password
                if not _verify_invoice_admin_password(request):
                    return redirect('egg_pos_packing')
                obj = reverse_input_receipt(receipt_id=int(request.POST.get('receipt_id')), user=request.user,
                                            reason=request.POST.get('reason'))
                messages.success(request, f'Reversed material receipt #{obj.pk} on its original accounting date. You may now enter the corrected receipt.')
            elif action == 'recipe_line':
                material = RetailInputMaterial.objects.get(pk=int(request.POST.get('material_id')))
                if material.kind != RetailInputMaterial.INGREDIENT:
                    raise ValueError('Choose only bulk contents here. Set the jar or pouch on the Product Master page.')
                row = save_recipe_line(
                    product_id=int(request.POST.get('product_id')),
                    material_id=int(request.POST.get('material_id')),
                    per_unit=request.POST.get('per_unit'), user=request.user,
                )
                messages.success(request, f'Updated recipe for {row.recipe.product.name}: {row.material.name}, {row.qty_per_unit} {row.material.unit} per finished unit.')
            elif action == 'recipe_remove':
                remove_recipe_line(line_id=int(request.POST.get('line_id')))
                messages.success(request, 'Recipe line removed. Historical packing batches are unchanged.')
            elif action == 'packing':
                expiry = (request.POST.get('finished_expiry_date') or '').strip()
                if expiry:
                    expiry = date.fromisoformat(expiry)
                run, created = pack_finished_goods(
                    product_id=int(request.POST.get('product_id')),
                    quantity=request.POST.get('quantity'),
                    packed_date=request.POST.get('packed_date'),
                    token=request.POST.get('token'), user=request.user,
                    notes=(request.POST.get('notes') or '').strip(), finished_expiry_date=expiry or None,
                    normal_losses={k.removeprefix('loss_'): v for k, v in request.POST.items()
                                   if k.startswith('loss_') and v.strip()},
                )
                messages.success(request, f'{"Packed" if created else "Already recorded"} {run.quantity} × {run.product.name} into Retail POS lot {run.finished_lot.lot_code}; cost Rs {run.total_cost:,.2f}.')
            else:
                raise ValueError('Unknown action.')
            return redirect('egg_pos_packing')
        except Exception as exc:
            messages.error(request, str(exc))
            return redirect('egg_pos_packing')

    mats = list(RetailInputMaterial.objects.all().prefetch_related('lots'))
    for mat in mats:
        mat.balance = sum((lot.quantity_remaining for lot in mat.lots.all()), Decimal('0'))
        mat.stock_value = sum((lot.quantity_remaining * lot.unit_cost for lot in mat.lots.all()), Decimal('0'))
        mat.is_low = mat.balance <= mat.low_stock_at
    recipes = list(RetailPackingRecipe.objects.select_related('product').prefetch_related('lines__material'))
    return render(request, 'api/egg_pos_packing.html', {
        'today': timezone.localdate(),
        'materials': mats,
        'suppliers': list(EggPOSSupplier.objects.filter(is_active=True).order_by('name')),
        'products': list(EggPOSProduct.objects.filter(is_active=True).exclude(category='egg').order_by('name')),
        'recipes': recipes,
        'receipts': list(RetailInputLot.objects.select_related('material', 'supplier', 'created_by').order_by('-received_date', '-id')[:30]),
        'runs': list(RetailPackingRun.objects.select_related('product', 'finished_lot').order_by('-packed_date', '-id')[:30]),
        'receipt_token': uuid4(), 'packing_token': uuid4(),
    })
