from datetime import date, timedelta
from uuid import uuid4
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.contrib.auth import authenticate
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.contrib.auth.models import User
from django.db import transaction
from django.db.models import Q, Sum
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.urls import reverse
from django.views.decorators.http import require_http_methods, require_POST

from api.models.egg_pos import (
    EggPOSFarmTransfer,
    EggPOSFarmTransferPayment,
    EggPOSFarmTransferItem,
    EggPOSInventoryLot,
    EggPOSInventoryWriteOff,
    EggPOSProduct,
    RetailProductCategory,
    EggPOSCustomer,
    EggPOSPurchase,
    EggPOSPurchaseItem,
    EggPOSSale,
    EggPOSSalePayment,
    EggPOSSaleItem,
    EggPOSSupplier,
    EggPOSUserAccess,
    EggPOSSupplierPayment,
    EggPOSExpense,
    EggPOSCashSettlement,
    EggPOSCashHandoverRequest,
    EggPOSCommissionPeriod,
    EggPOSCommissionPayment,
    EggPOSCommissionAdvancePayment,
    EggPOSOwnerCapitalTransaction,
)
from api.models.retail_packaging import RetailInputLot
from api.models.sensor import Batch
from api.models.online_shop import OnlineOrder
from api.models.accounting import ChartOfAccount, JournalEntry, JournalLine
from api.models.egg_pos_supplier_payment_audit import EggPOSSupplierPaymentMethodAudit
from api.services.egg_pos import (
    ZERO,
    allocate_fifo_to_sale_item,
    available_product_stock,
    can_manage,
    can_sell,
    farm_egg_stock,
    is_admin,
    make_lot_code,
    money,
    reverse_sale,
)
from api.services.accounting import (
    account_activity,
    customer_balance as gl_customer_balance,
    ensure_default_accounts,
    income_statement as build_income_statement,
    normal_account_balance,
    party_activity,
    staff_cash_balance,
    staff_commission_balance,
    staff_reimbursement_balance,
    supplier_balance as gl_supplier_balance,
    trial_balance as build_trial_balance,
)
from api.services.egg_pos_corrections import edit_invoice, reverse_invoice, restore_invoice
from api.services.egg_pos_commission_advances import (
    record_commission_cash_payment, apply_commission_advances, commission_account_summary,
)
from api.services.egg_pos_commission_reporting import (
    unposted_date_ranges, next_commission_start, commission_with_loss,
)
from api.services.egg_pos_accounting import (
    commission_preview,
    sync_cash_settlement,
    sync_commission_payment,
    sync_commission_period,
    sync_expense,
    sync_farm_transfer,
    sync_farm_transfer_payment,
    sync_purchase,
    sync_sale_invoice,
    sync_sale_payment,
    sync_supplier_payment,
    sync_owner_capital,
)


def _deny(request, message="You do not have Egg POS access."):
    messages.error(request, message)
    return redirect("dashboard")


def _parse_positive_int(value, label):
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(f"{label} must be a whole number.")
    if number <= 0:
        raise ValueError(f"{label} must be greater than zero.")
    return number


def _parse_money(value, label, allow_zero=False):
    try:
        amount = money(Decimal(value))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{label} is invalid.")
    if amount < ZERO or (not allow_zero and amount <= ZERO):
        rule = "zero or greater" if allow_zero else "greater than zero"
        raise ValueError(f"{label} must be {rule}.")
    return amount


UNIT_COST_QUANT = Decimal("0.000001")


def _parse_unit_cost(value, label):
    try:
        amount = Decimal(value).quantize(UNIT_COST_QUANT)
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"{label} is invalid.")
    if amount <= ZERO:
        raise ValueError(f"{label} must be greater than zero.")
    return amount


def _parse_date(value, label, default=None):
    if not value:
        return default or timezone.localdate()
    try:
        return date.fromisoformat(value)
    except ValueError:
        raise ValueError(f"{label} is invalid.")


def _stock_rows(products):
    rows = []
    today = timezone.localdate()
    for product in products:
        lots = list(
            EggPOSInventoryLot.objects.filter(product=product, quantity_remaining__gt=0)
            .select_related("supplier", "farm_batch", "purchase", "farm_transfer")
            .order_by("received_date", "id")
        )
        sellable_lots = [
            lot for lot in lots
            if lot.received_date <= today
            and (not lot.expiry_date or lot.expiry_date >= today)
        ]
        expired_lots = [
            lot for lot in lots
            if lot.expiry_date and lot.expiry_date < today
        ]
        current = sum(int(lot.quantity_remaining or 0) for lot in sellable_lots)
        expired = sum(int(lot.quantity_remaining or 0) for lot in expired_lots)
        purchased = sum(
            int(lot.quantity_remaining or 0)
            for lot in sellable_lots
            if lot.source_type == "purchase"
        )
        farm = sum(
            int(lot.quantity_remaining or 0)
            for lot in sellable_lots
            if lot.source_type == "farm"
        )
        value = sum((lot.stock_value for lot in sellable_lots), ZERO)
        from api.services.online_shop import reserved_quantity
        from api.services.egg_pos_mixed_sources import packed_source_reserved
        is_grouped = product.selling_product_id or product.source_skus.exists()
        # Source-specific reserves only become fixed when the carton is packed;
        # earlier web orders hold quantity at the combined selling-product level.
        online_reserved = packed_source_reserved(product.pk) if is_grouped else reserved_quantity(product.pk)
        free_stock = max(0, current - online_reserved)

        # Dashboard stock bars must represent how much of the currently-open
        # inventory lots is still remaining.  Using the raw egg count as a CSS
        # percentage (e.g. 270 -> 270%) makes almost every bar look full.
        # We therefore compare remaining eggs with the original quantity of the
        # sellable lots that are still open. Fully depleted lots are already
        # excluded from ``lots`` by the queryset above.
        stock_reference = sum(int(lot.quantity_received or 0) for lot in sellable_lots)
        if stock_reference > 0:
            stock_percent = min(100, max(0, round((current / stock_reference) * 100)))
        else:
            stock_percent = 0

        rows.append({
            "product": product,
            "stock": current,
            "online_reserved": online_reserved,
            "source_reservation": bool(is_grouped),
            "free_stock": free_stock,
            "stock_reference": stock_reference,
            "stock_percent": stock_percent,
            "expired_stock": expired,
            "purchase_stock": purchased,
            "farm_stock": farm,
            "stock_value": money(value),
            "low_stock": current <= int(product.low_stock_eggs or 0),
            # Keep both key names because the admin inventory and the
            # salesperson mobile dashboard use these practical-unit values.
            "crates": current // 360,
            "trays": current // 30,
            "dozens": current // 12,
            "max_crates": current // 360,
            "max_trays": current // 30,
            "max_dozens": current // 12,
            "lots": lots,
        })
    return rows


def _customer_sales_totals(sales):
    sales = list(sales)
    invoiced = money(sum((Decimal(sale.net_total or 0) for sale in sales), ZERO))
    paid = money(sum((Decimal(sale.amount_paid or 0) for sale in sales), ZERO))
    outstanding = money(sum((Decimal(sale.balance_due or 0) for sale in sales), ZERO))
    return {
        "invoice_count": len(sales),
        "invoiced": invoiced,
        "paid": paid,
        "outstanding": outstanding,
    }


def _customer_row(customer, user, manage):
    all_sales = list(customer.sales.filter(is_reversed=False))
    overall = _customer_sales_totals(all_sales)

    if manage:
        visible_sales = all_sales
    else:
        visible_sales = [
            sale
            for sale in all_sales
            if sale.created_by_id == user.id
        ]

    visible = _customer_sales_totals(visible_sales)

    last_sale_date = None
    if visible_sales:
        last_sale_date = max(sale.sale_date for sale in visible_sales)

    return {
        "customer": customer,
        "overall": overall,
        "visible": visible,
        "last_sale_date": last_sale_date,
    }


@login_required
def dashboard(request):
    if not can_sell(request.user):
        return _deny(request)

    today = timezone.localdate()
    products = list(EggPOSProduct.objects.filter(is_active=True).order_by("name"))
    stock_rows = _stock_rows(products)

    sales_qs = EggPOSSale.objects.filter(sale_date=today, is_reversed=False)
    if not can_manage(request.user):
        sales_qs = sales_qs.filter(created_by=request.user)

    today_sales_count = sales_qs.count()
    today_revenue = money(sales_qs.aggregate(total=Sum("net_total"))["total"] or ZERO)
    today_profit = money(sales_qs.aggregate(total=Sum("profit_total"))["total"] or ZERO)
    # Gross sale profit is unchanged for commission calculations. Inventory
    # losses appear as separate COGS/expense entries on the income statement.
    today_stock_loss = money(EggPOSInventoryWriteOff.objects.filter(
        writeoff_date=today, is_voided=False,
    ).aggregate(total=Sum("total_cost"))["total"] or ZERO) if can_manage(request.user) else ZERO
    today_eggs_sold = int(
        EggPOSSaleItem.objects.filter(sale__in=sales_qs).filter(product__category="egg")
        .aggregate(total=Sum("quantity"))["total"] or 0
    )

    month_start = today.replace(day=1)
    month_sales_qs = EggPOSSale.objects.filter(
        is_reversed=False,
        sale_date__gte=month_start,
        sale_date__lte=today,
    )
    if not can_manage(request.user):
        month_sales_qs = month_sales_qs.filter(created_by=request.user)

    month_revenue = money(
        month_sales_qs.aggregate(total=Sum("net_total"))["total"] or ZERO
    )
    month_eggs_sold = int(
        EggPOSSaleItem.objects.filter(sale__in=month_sales_qs).filter(product__category="egg")
        .aggregate(total=Sum("quantity"))["total"] or 0
    )

    total_stock = sum(row["stock"] for row in stock_rows)
    stock_value = money(sum((row["stock_value"] for row in stock_rows), ZERO))
    low_stock_count = sum(1 for row in stock_rows if row["low_stock"])
    active_product_count = len(products)
    farm_stock_total = sum(row["farm_stock"] for row in stock_rows)
    purchase_stock_total = sum(row["purchase_stock"] for row in stock_rows)

    recent_sales = EggPOSSale.objects.filter(is_reversed=False).select_related("created_by")
    if not can_manage(request.user):
        recent_sales = recent_sales.filter(created_by=request.user)
    recent_sales = recent_sales.order_by("-sale_date", "-id")[:10]

    manage = can_manage(request.user)
    salesperson_cash_balance = money(staff_cash_balance(request.user)) if not manage else money(normal_account_balance("1040", as_of=today))
    pending_expense_count = EggPOSExpense.objects.filter(status="pending").count() if manage else EggPOSExpense.objects.filter(status="pending", used_by=request.user).count()
    pending_handover = ZERO
    salesperson_cash_to_submit = salesperson_cash_balance
    commission_summary = {"month_earned": ZERO, "month_received": ZERO, "balance_due": ZERO}
    week_commission_preview = None
    if not manage:
        pending_handover = _pending_handover_total(request.user)
        salesperson_cash_to_submit = money(max(Decimal(salesperson_cash_balance) - Decimal(pending_handover), ZERO))
        commission_summary = _commission_summary(request.user, today)
        week_start = today - timedelta(days=today.weekday())
        week_commission_preview = commission_preview(request.user, week_start, today)

    farm_transfer_payable = ZERO
    farm_transfer_total = ZERO
    farm_transfer_paid = ZERO
    if manage:
        farm_transfers = list(
            EggPOSFarmTransfer.objects
            .prefetch_related("items", "payments")
            .order_by("-transfer_date", "-id")
        )
        farm_transfer_total = money(sum((Decimal(t.total_amount or 0) for t in farm_transfers), ZERO))
        farm_transfer_paid = money(sum((Decimal(t.amount_paid or 0) for t in farm_transfers), ZERO))
        farm_transfer_payable = money(sum((Decimal(t.balance_due or 0) for t in farm_transfers), ZERO))

    return render(request, "api/egg_pos_dashboard.html", {
        "stock_rows": stock_rows,
        "today_sales_count": today_sales_count,
        "today_revenue": today_revenue,
        "today_profit": today_profit,
        "today_stock_loss": today_stock_loss,
        "today_eggs_sold": today_eggs_sold,
        "month_revenue": month_revenue,
        "month_eggs_sold": month_eggs_sold,
        "total_stock": total_stock,
        "stock_value": stock_value,
        "low_stock_count": low_stock_count,
        "active_product_count": active_product_count,
        "farm_stock_total": farm_stock_total,
        "purchase_stock_total": purchase_stock_total,
        "recent_sales": recent_sales,
        "farm_transfer_total": farm_transfer_total,
        "farm_transfer_paid": farm_transfer_paid,
        "farm_transfer_payable": farm_transfer_payable,
        "can_manage_pos": manage,
        "salesperson_cash_balance": salesperson_cash_balance,
        "salesperson_cash_to_submit": salesperson_cash_to_submit,
        "pending_handover": pending_handover,
        "pending_expense_count": pending_expense_count,
        "commission_summary": commission_summary,
        "week_commission_preview": week_commission_preview,
    })


@login_required
def inventory(request):
    if not can_sell(request.user):
        return _deny(request)
    products = EggPOSProduct.objects.filter(is_active=True).order_by("name")
    stock_rows = _stock_rows(products)
    from api.services.egg_pos_mixed_sources import source_ids
    from api.services.online_shop import reserved_quantity
    grouped_stock = []
    for primary in EggPOSProduct.objects.filter(is_active=True, selling_product__isnull=True).order_by('name'):
        if not primary.source_skus.exists():
            continue
        relevant = [row for row in stock_rows if row['product'].pk in source_ids(primary.pk)]
        total = sum(row['stock'] for row in relevant)
        cost = sum((row['stock_value'] for row in relevant), ZERO)
        reserved = reserved_quantity(primary.pk)
        grouped_stock.append({'primary': primary, 'rows': relevant, 'stock': total,
                              'reserved': reserved, 'free': max(0, total-reserved),
                              'average_cost': (cost / total) if total else ZERO})
    manage = can_manage(request.user)
    return render(request, "api/egg_pos_inventory.html", {
        'grouped_stock': grouped_stock,
        "stock_rows": stock_rows,
        "can_manage_pos": manage,
        "total_stock": sum(row["stock"] for row in stock_rows),
        "total_stock_value": money(sum((row["stock_value"] for row in stock_rows), ZERO)),
        "low_stock_count": sum(1 for row in stock_rows if row["low_stock"]),
        "expired_stock_total": sum(row["expired_stock"] for row in stock_rows),
        "products_in_stock": sum(1 for row in stock_rows if row["stock"] > 0),
    })


@login_required
@require_http_methods(["GET", "POST"])
def products(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can manage products.")

    if request.method == "POST":
        try:
            if request.POST.get('action') in ('add_category', 'update_category'):
                if not request.user.is_superuser:
                    raise ValueError('Only a superuser can manage categories.')
                from django.utils.text import slugify
                label = (request.POST.get('category_name') or '').strip()
                if not label or len(label) > 80:
                    raise ValueError('Enter a category name of up to 80 characters.')
                if request.POST.get('action') == 'add_category':
                    code = slugify(label)[:40]
                    if not code or code == 'all':
                        raise ValueError('Choose a different category name.')
                    RetailProductCategory.objects.create(code=code, name=label)
                else:
                    obj = RetailProductCategory.objects.get(pk=request.POST['category_id'])
                    obj.name = label
                    obj.is_active = obj.code == 'egg' or request.POST.get('active') == 'on'
                    obj.save(update_fields=['name', 'is_active'])
                messages.success(request, 'Category saved. Existing products and stock are unchanged.')
                return redirect('egg_pos_products')
            if request.POST.get('action') == 'edit_product':
                if not request.user.is_superuser:
                    raise ValueError('Only a superuser can edit product details.')
                product = EggPOSProduct.objects.get(pk=request.POST['product_id'])
                name = (request.POST.get('name') or '').strip()
                if not name or len(name) > 120:
                    raise ValueError('Enter a product name of up to 120 characters.')
                price = _parse_money(request.POST.get('default_sale_price'), 'Default sale price', allow_zero=True)
                low = int(request.POST.get('low_stock_eggs') or 0)
                if low < 0:
                    raise ValueError('Low stock level cannot be negative.')
                product.name = name
                product.default_sale_price = price
                product.low_stock_eggs = low
                product.notes = (request.POST.get('notes') or '').strip()
                product.save(update_fields=['name', 'default_sale_price', 'low_stock_eggs', 'notes', 'updated_at'])
                messages.success(request, 'Product details saved. SKU, weight and stock unchanged.')
                return redirect('egg_pos_products')
            if request.POST.get('action') == 'link_source':
                source = EggPOSProduct.objects.get(pk=int(request.POST['source_id']))
                raw_primary = (request.POST.get('selling_product') or '').strip()
                primary = EggPOSProduct.objects.get(pk=int(raw_primary), selling_product__isnull=True) if raw_primary else None
                if primary and source.category != primary.category:
                    raise ValueError('Cannot combine eggs, ghee and honey in the same selling SKU group.')
                if primary and not source.is_egg:
                    raise ValueError('Jar products must use their own sellable SKU.')
                if primary and (source.pk == primary.pk or source.source_skus.exists()):
                    raise ValueError('A source SKU cannot point to itself or to a nested selling group.')
                if source.online_offers.filter(is_active=True).exists():
                    raise ValueError('Deactivate online offers for this source SKU before linking it.')
                from api.models.online_shop import OnlineOrderItem
                if OnlineOrderItem.objects.filter(product=source, order__status__in=('reserved','confirmed','packed','dispatched')).exists():
                    raise ValueError('This SKU has active online orders and cannot be regrouped yet.')
                source.selling_product = primary
                source.save(update_fields=['selling_product'])
                messages.success(request, f'{source.sku} source SKU mapping updated.')
                return redirect('egg_pos_products')
            if request.POST.get('action') in ('set_container', 'set_packaging'):
                from api.services.retail_packaging import set_product_packaging
                product = EggPOSProduct.objects.get(pk=int(request.POST['product_id']))
                selected = (request.POST.get('container_material_id') or '').strip()
                label = (request.POST.get('label_material_id') or '').strip()
                if request.POST.get('action') == 'set_container' and 'label_material_id' not in request.POST:
                    # Support an old open browser tab without unexpectedly clearing its label.
                    recipe = getattr(product, 'retail_packing_recipe', None)
                    label = str(recipe.primary_label_material_id or '') if recipe else ''
                set_product_packaging(
                    product_id=product.pk,
                    container_material_id=int(selected) if selected else None,
                    label_material_id=int(label) if label else None,
                )
                messages.success(request, f'Jar / pouch and label updated for {product.name}. No stock was deducted.')
                return redirect('egg_pos_products')
            name = (request.POST.get("name") or "").strip()
            sku = (request.POST.get("sku") or "").strip().upper()
            if not name or not sku:
                raise ValueError("Product name and SKU are required.")
            category = (request.POST.get('category') or 'egg').strip()
            if not RetailProductCategory.objects.filter(code=category, is_active=True).exists():
                raise ValueError('Choose an active product category.')
            weight_raw = (request.POST.get("weight_grams") or "").strip()
            weight = Decimal(weight_raw) if weight_raw else None
            if weight is not None and (not weight.is_finite() or weight <= 0):
                raise ValueError('Pack / egg weight must be positive.')
            if category != 'egg' and (not weight or weight < 1):
                raise ValueError('Enter the net grams on the finished pack (e.g. 500 or 1000).')
            primary = (EggPOSProduct.objects.get(pk=int(request.POST['selling_product']), selling_product__isnull=True)
                       if request.POST.get('selling_product') else None)
            if primary and (primary.category != category or category != 'egg'):
                raise ValueError('Selling groups can only combine matching egg product SKUs.')
            price = _parse_money(request.POST.get("default_sale_price") or "0", "Default sale price", allow_zero=True)
            low_stock = int(request.POST.get("low_stock_eggs") or (100 if category == 'egg' else 5))
            if low_stock < 0:
                raise ValueError("Low stock level cannot be negative.")
            # Product creation and its packaging assignment succeed or roll back together.
            with transaction.atomic():
                product = EggPOSProduct.objects.create(
                    name=name,
                    sku=sku,
                    category=category,
                    selling_product=primary,
                    weight_grams=weight,
                    default_sale_price=price,
                    low_stock_eggs=low_stock,
                    notes=(request.POST.get("notes") or "").strip(),
                )
                selected = (request.POST.get('container_material_id') or '').strip()
                label = (request.POST.get('label_material_id') or '').strip()
                if selected or label:
                    from api.services.retail_packaging import set_product_packaging
                    set_product_packaging(
                        product_id=product.pk,
                        container_material_id=int(selected) if selected else None,
                        label_material_id=int(label) if label else None,
                    )
            messages.success(request, f"{name} added to Egg POS products.")
            return redirect("egg_pos_products")
        except Exception as error:
            messages.error(request, str(error))

    from api.models.retail_packaging import RetailInputMaterial
    all_products = EggPOSProduct.objects.all()
    search = (request.GET.get('q') or '').strip()
    category_filter = request.GET.get('category', '')
    selected_products = all_products
    if search:
        selected_products = selected_products.filter(Q(name__icontains=search) | Q(sku__icontains=search))
    if category_filter:
        selected_products = selected_products.filter(category=category_filter)
    from django.core.paginator import Paginator
    page = Paginator(selected_products.select_related(
        'retail_packing_recipe__primary_packaging_material',
        'retail_packing_recipe__primary_label_material',
    ).order_by('name'), 25).get_page(request.GET.get('page'))
    for product in page.object_list:
        product.master_stock = available_product_stock(product)
    return render(request, "api/egg_pos_products.html", {
        "category_options": RetailProductCategory.options(active_only=True),
        "categories": RetailProductCategory.objects.all(),
        "category_filter": category_filter,
        "search": search,
        "product_count": all_products.count(),
        "page": page,
        "products": page.object_list,
        "primary_products": EggPOSProduct.objects.filter(selling_product__isnull=True).order_by('name'),
        "packaging_options": list(RetailInputMaterial.objects.filter(
            kind='packaging', packaging_role='container', unit='each', is_active=True,
        ).order_by('name')),
        "label_options": list(RetailInputMaterial.objects.filter(
            kind='packaging', packaging_role='label', unit='each', is_active=True,
        ).order_by('name')),
    })


@login_required
@require_http_methods(["GET", "POST"])
def suppliers(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can manage suppliers.")

    if request.method == "POST":
        name = (request.POST.get("name") or "").strip()
        if not name:
            messages.error(request, "Supplier name is required.")
        else:
            try:
                EggPOSSupplier.objects.create(
                    name=name,
                    phone=(request.POST.get("phone") or "").strip(),
                    address=(request.POST.get("address") or "").strip(),
                    notes=(request.POST.get("notes") or "").strip(),
                )
                messages.success(request, f"Supplier {name} added.")
                return redirect("egg_pos_suppliers")
            except Exception as error:
                messages.error(request, str(error))

    today = timezone.localdate()
    month_start = today.replace(day=1)
    suppliers = list(EggPOSSupplier.objects.all().order_by("name"))
    for supplier in suppliers:
        supplier.dashboard_balance = money(gl_supplier_balance(supplier, as_of=today))
        supplier.dashboard_status = ("payable" if supplier.dashboard_balance > ZERO else
                                     "credit" if supplier.dashboard_balance < ZERO else "settled")
        supplier.dashboard_credit = abs(supplier.dashboard_balance)
    suppliers.sort(key=lambda s: (-s.dashboard_balance, s.name.lower()))
    retail = EggPOSPurchase.objects.filter(is_voided=False, purchase_date__range=(month_start, today)).prefetch_related("items")
    materials = RetailInputLot.objects.filter(reversed_at__isnull=True, received_date__range=(month_start, today))
    payments = EggPOSSupplierPayment.objects.filter(payment_date__range=(month_start, today))
    return render(request, "api/egg_pos_suppliers.html", {
        "suppliers": suppliers,
        "total_suppliers": len(suppliers),
        "payable_count": sum(s.dashboard_balance > ZERO for s in suppliers),
        "total_payable": money(sum((max(s.dashboard_balance, ZERO) for s in suppliers), ZERO)),
        "total_credit": money(sum((max(-s.dashboard_balance, ZERO) for s in suppliers), ZERO)),
        "month_purchases": money(sum((p.payable_total for p in retail), ZERO) + (materials.aggregate(total=Sum("total_cost"))["total"] or ZERO)),
        "month_payments": money((payments.aggregate(total=Sum("amount"))["total"] or ZERO) + (materials.exclude(payment_method="payable").aggregate(total=Sum("total_cost"))["total"] or ZERO)),
        "month_label": today.strftime("%B %Y"),
    })


@login_required
def purchase_list(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can view purchases.")
    purchases = list(
        EggPOSPurchase.objects
        .select_related("supplier", "created_by")
        .prefetch_related("items__product", "items__lot", "payments")[:100]
    )
    for purchase in purchases:
        items = list(purchase.items.all())
        purchase.total_eggs = sum(int(item.quantity or 0) for item in items)
        purchase.remaining_eggs = sum(
            int(item.lot.quantity_remaining or 0)
            for item in items if item.lot_id and item.lot
        )
        purchase.sold_eggs = 0 if purchase.is_voided else max(purchase.total_eggs - purchase.remaining_eggs, 0)
    return render(request, "api/egg_pos_purchases.html", {
        "purchases": purchases,
    })


@login_required
@require_POST
def void_purchase(request, purchase_id):
    """Admin-only, password-confirmed, audited stock + journal reversal."""
    if not _invoice_admin(request):
        return _deny(request, "Only a Django administrator can void supplier purchases.")
    if not _verify_invoice_admin_password(request):
        return redirect("egg_pos_purchase_list")
    reason = (request.POST.get("reason") or "").strip()
    if len(reason) < 8:
        messages.error(request, "Please enter a meaningful void reason (at least 8 characters).")
        return redirect("egg_pos_purchase_list")
    try:
        from api.services.egg_pos_purchase_void import void_supplier_purchase
        void_supplier_purchase(purchase_id=purchase_id, actor=request.user, reason=reason)
    except ValueError as exc:
        messages.error(request, str(exc))
    except Exception:
        # Do not expose internal server details to users; preserve for server logs.
        import logging
        logging.getLogger(__name__).exception("Purchase void failed for #%s", purchase_id)
        messages.error(request, "Unable to void this purchase. No changes were saved; check server logs.")
    else:
        messages.success(request, f"Purchase #{purchase_id} voided. Stock removed and accounting reversed; audit retained.")
    return redirect("egg_pos_purchase_list")


@login_required
@require_http_methods(["GET", "POST"])
def add_purchase(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can add purchases.")

    products_qs = EggPOSProduct.objects.filter(is_active=True).order_by("name")
    suppliers_qs = EggPOSSupplier.objects.filter(is_active=True).order_by("name")

    if request.method == "POST":
        try:
            supplier = get_object_or_404(EggPOSSupplier, pk=request.POST.get("supplier"), is_active=True)
            purchase_date = _parse_date(request.POST.get("purchase_date"), "Purchase date")
            transport_cost = _parse_money(request.POST.get("transport_cost") or "0", "Transport cost", allow_zero=True)
            transport_method = (request.POST.get("transport_payment_method") or "cash").strip()
            valid_transport_methods = {value for value, _ in EggPOSPurchase.TRANSPORT_PAYMENT_CHOICES}
            if transport_method not in valid_transport_methods:
                raise ValueError("Select a valid transport payment source.")

            product_ids = request.POST.getlist("product_id")
            quantities = request.POST.getlist("quantity")
            costs = request.POST.getlist("unit_cost")
            line_totals = request.POST.getlist("line_total_cost")
            expiries = request.POST.getlist("expiry_date")
            sticker_costs = request.POST.getlist("sticker_cost_total")

            rows = []
            total_qty = 0
            for index, product_id in enumerate(product_ids):
                if not product_id:
                    continue
                product = get_object_or_404(EggPOSProduct, pk=product_id, is_active=True)
                qty = _parse_positive_int(quantities[index] if index < len(quantities) else None, "Quantity")
                unit_raw = (costs[index] if index < len(costs) else "") or ""
                total_raw = (line_totals[index] if index < len(line_totals) else "") or ""
                if str(total_raw).strip():
                    line_cost = _parse_money(total_raw, "Line purchase cost")
                    unit_cost = (Decimal(line_cost) / Decimal(qty)).quantize(UNIT_COST_QUANT)
                else:
                    unit_cost = _parse_unit_cost(unit_raw, "Unit cost")
                expiry = _parse_date(expiries[index], "Expiry date", default=None) if index < len(expiries) and expiries[index] else None
                if expiry and expiry < purchase_date:
                    raise ValueError("Expiry date cannot be before purchase date.")
                sticker_cost = _parse_money(
                    sticker_costs[index] if index < len(sticker_costs) and sticker_costs[index] else '0',
                    'RayNoor sticker cost', allow_zero=True,
                )
                rows.append((product, qty, unit_cost, expiry, sticker_cost))
                total_qty += qty
            if not rows:
                raise ValueError("Add at least one purchase item.")

            transport_per_egg = (
                (Decimal(transport_cost) / Decimal(total_qty)).quantize(UNIT_COST_QUANT)
                if total_qty and transport_cost > ZERO else Decimal("0.000000")
            )

            with transaction.atomic():
                purchase = EggPOSPurchase.objects.create(
                    supplier=supplier,
                    purchase_date=purchase_date,
                    reference=(request.POST.get("reference") or "").strip(),
                    transport_cost=transport_cost,
                    transport_payment_method=transport_method,
                    notes=(request.POST.get("notes") or "").strip(),
                    created_by=request.user,
                )
                for number, (product, qty, unit_cost, expiry, sticker_cost) in enumerate(rows, start=1):
                    item = EggPOSPurchaseItem.objects.create(
                        purchase=purchase,
                        product=product,
                        quantity=qty,
                        unit_cost=unit_cost,
                        sticker_cost_total=sticker_cost,
                    )
                    sticker_per_unit = (Decimal(sticker_cost) / Decimal(qty)).quantize(UNIT_COST_QUANT)
                    landed_unit_cost = (Decimal(unit_cost) + transport_per_egg + sticker_per_unit).quantize(UNIT_COST_QUANT)
                    lot = EggPOSInventoryLot.objects.create(
                        product=product,
                        source_type="purchase",
                        supplier=supplier,
                        purchase=purchase,
                        lot_code=make_lot_code("PUR", purchase.id, number),
                        received_date=purchase_date,
                        expiry_date=expiry,
                        quantity_received=qty,
                        quantity_remaining=qty,
                        unit_cost=landed_unit_cost,
                        notes=(
                            f"Purchase #{purchase.id} {purchase.reference} | "
                            f"Base Rs {unit_cost:.4f}/{product.stock_unit} + "
                            f"transport Rs {transport_per_egg:.4f}/{product.stock_unit} + "
                            f"RayNoor sticker Rs {sticker_per_unit:.4f}/{product.stock_unit}"
                        ).strip(),
                    )
                    item.lot = lot
                    item.save(update_fields=["lot"])
                sync_purchase(purchase)

            messages.success(
                request,
                f"Purchase #{purchase.id} saved. Transport Rs {transport_cost:,.2f} was included in FIFO landed cost.",
            )
            return redirect("egg_pos_purchase_list")
        except Exception as error:
            messages.error(request, str(error))

    return render(request, "api/egg_pos_purchase_add.html", {
        "products": products_qs,
        "suppliers": suppliers_qs,
        "transport_methods": EggPOSPurchase.TRANSPORT_PAYMENT_CHOICES,
        "today": timezone.localdate(),
    })


@login_required
@require_http_methods(["GET", "POST"])
def edit_purchase(request, purchase_id):
    """Admin-safe correction of purchase value/transport without changing physical stock.

    Product and quantity are intentionally locked because changing them after FIFO
    activity would require a stock-adjustment workflow. Cost corrections are pushed
    through inventory lots, historical FIFO allocations, sale COGS, journals, and
    any *unpaid* posted commission periods. A paid/part-paid commission period blocks
    the correction so accounting cannot silently diverge.
    """
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can correct purchases.")

    purchase = get_object_or_404(
        EggPOSPurchase.objects
        .select_related("supplier", "created_by")
        .prefetch_related(
            "items__product",
            "items__lot__sale_allocations__sale_item__sale__created_by",
            "payments",
        ),
        pk=purchase_id,
    )
    if purchase.is_voided:
        messages.error(request, "This purchase has already been voided and cannot be edited.")
        return redirect("egg_pos_purchase_list")
    items = list(purchase.items.all())
    suppliers_qs = EggPOSSupplier.objects.filter(is_active=True).order_by("name")

    for item in items:
        item.current_line_total = money(item.line_total)
        item.remaining_eggs = int(item.lot.quantity_remaining or 0) if item.lot_id else 0
        item.transferred_eggs = (sum(t.quantity for t in item.lot.sku_transfers_out.filter(is_reversed=False)) if item.lot_id else 0)
        # Stock reductions may be from sales OR audited damage. Never label
        # damaged eggs/jars as sold on supplier purchase corrections.
        item.sold_eggs = int(item.lot.sale_allocations.filter(
            sale_item__sale__is_reversed=False,
        ).aggregate(q=Sum("quantity"))["q"] or 0) if item.lot_id else 0
        item.damaged_units = int(item.lot.writeoffs.filter(
            is_voided=False,
        ).aggregate(q=Sum("quantity"))["q"] or 0) if item.lot_id else 0

    # Prevent cost/supplier edits after a recorded return without revaluation.
    if request.method == "POST" and purchase.supplier_returns.filter(is_voided=False).exists():
        messages.error(request, "This purchase has active supplier returns. Reconcile/reverse returns before editing purchase costs or supplier.")
        return redirect("egg_pos_purchase_returns")

    if request.method == "POST":
        try:
            reason = (request.POST.get("correction_reason") or "").strip()
            if not reason:
                raise ValueError("Enter a reason for the correction so the audit trail is clear.")

            supplier = get_object_or_404(
                EggPOSSupplier,
                pk=request.POST.get("supplier"),
                is_active=True,
            )
            transport_cost = _parse_money(
                request.POST.get("transport_cost") or "0",
                "Transport cost",
                allow_zero=True,
            )
            transport_method = (request.POST.get("transport_payment_method") or "cash").strip()
            valid_transport_methods = {value for value, _ in EggPOSPurchase.TRANSPORT_PAYMENT_CHOICES}
            if transport_method not in valid_transport_methods:
                raise ValueError("Select a valid transport payment source.")

            posted_item_ids = request.POST.getlist("item_id")
            posted_totals = request.POST.getlist("line_total_cost")
            if len(posted_item_ids) != len(items) or len(posted_totals) != len(items):
                raise ValueError("Purchase items do not match. Refresh the page and try again.")

            new_line_totals = {}
            for idx, raw_id in enumerate(posted_item_ids):
                try:
                    item_id = int(raw_id)
                except (TypeError, ValueError):
                    raise ValueError("Invalid purchase item.")
                if not any(item.id == item_id for item in items):
                    raise ValueError("A purchase item does not belong to this purchase.")
                new_line_totals[item_id] = _parse_money(
                    posted_totals[idx],
                    "Correct total cost",
                )

            total_qty = sum(int(item.quantity or 0) for item in items)
            if total_qty <= 0:
                raise ValueError("Purchase quantity is invalid.")
            transport_per_egg = (
                (Decimal(transport_cost) / Decimal(total_qty)).quantize(UNIT_COST_QUANT)
                if transport_cost > ZERO else Decimal("0.000000")
            )

            # Check paid commission history before touching COGS. Unpaid periods can
            # be recalculated automatically, but paid periods require a formal
            # adjustment and therefore block this correction.
            affected_sales = {}
            for item in items:
                if not item.lot_id:
                    continue
                for allocation in item.lot.sale_allocations.all():
                    sale = allocation.sale_item.sale
                    affected_sales[sale.id] = sale
                # All derived FIFO lots from audited SKU reclassifications must
                # be included when checking paid commission locks.
                for move in item.lot.sku_transfers_out.filter(is_reversed=False).select_related("destination_lot"):
                    for allocation in move.destination_lot.sale_allocations.all():
                        sale = allocation.sale_item.sale
                        affected_sales[sale.id] = sale

            locked_periods = []
            for sale in affected_sales.values():
                periods = EggPOSCommissionPeriod.objects.filter(
                    salesperson=sale.created_by,
                    period_start__lte=sale.sale_date,
                    period_end__gte=sale.sale_date,
                ).prefetch_related("payments")
                for period in periods:
                    if Decimal(period.amount_paid or 0) > ZERO:
                        locked_periods.append(period)
            if locked_periods:
                raise ValueError(
                    "This purchase has already affected sale(s) inside a paid/part-paid "
                    "commission period. Correct that commission with an adjustment first, "
                    "then edit the purchase cost."
                )

            old_base = money(purchase.total_amount)
            old_transport = money(purchase.transport_cost)
            old_landed = money(purchase.landed_total)
            new_base = money(sum((new_line_totals[item.id] for item in items), ZERO))
            new_landed = money(new_base + transport_cost + purchase.sticker_total)

            with transaction.atomic():
                purchase.supplier = supplier
                purchase.reference = (request.POST.get("reference") or "").strip()
                purchase.transport_cost = transport_cost
                purchase.transport_payment_method = transport_method

                stamp = timezone.localtime().strftime("%d %b %Y %H:%M")
                username = request.user.get_full_name().strip() or request.user.username
                audit = (
                    f"[Correction {stamp} by {username}] "
                    f"Base Rs {old_base:,.2f} -> Rs {new_base:,.2f}; "
                    f"Transport Rs {old_transport:,.2f} -> Rs {transport_cost:,.2f}; "
                    f"Landed Rs {old_landed:,.2f} -> Rs {new_landed:,.2f}. "
                    f"Reason: {reason}"
                )
                purchase.notes = "\n".join(filter(None, [(purchase.notes or "").strip(), audit]))
                purchase.save(update_fields=[
                    "supplier", "reference", "transport_cost",
                    "transport_payment_method", "notes",
                ])

                affected_sale_item_ids = set()
                for item in items:
                    line_total = new_line_totals[item.id]
                    base_unit_cost = (Decimal(line_total) / Decimal(item.quantity)).quantize(UNIT_COST_QUANT)
                    item.unit_cost = base_unit_cost
                    item.save(update_fields=["unit_cost"])

                    if not item.lot_id:
                        continue
                    lot = item.lot
                    sticker_per_unit = (Decimal(item.sticker_cost_total or 0) / Decimal(item.quantity)).quantize(UNIT_COST_QUANT)
                    landed_unit_cost = (base_unit_cost + transport_per_egg + sticker_per_unit).quantize(UNIT_COST_QUANT)
                    lot.supplier = supplier
                    lot.unit_cost = landed_unit_cost
                    lot.notes = (
                        f"Purchase #{purchase.id} {purchase.reference} | "
                        f"Base Rs {base_unit_cost:.6f}/egg + "
                        f"transport Rs {transport_per_egg:.6f}/unit + "
                        f"stickers Rs {sticker_per_unit:.6f}/unit | corrected {stamp}"
                    ).strip()
                    lot.save(update_fields=["supplier", "unit_cost", "notes"])
                    # Already-written-off units are part of this same purchased
                    # lot. Revalue their COGS/expense journal too; otherwise
                    # the trial balance inventory would be overstated after a
                    # supplier cost correction.
                    from api.services.egg_pos_wastage import revalue_writeoffs_for_lot
                    revalue_writeoffs_for_lot(lot=lot, new_unit_cost=landed_unit_cost, actor=request.user)

                    # SKU transfers are internal movements, not new purchases.
                    # Revalue their derivative lots and any subsequent sales or
                    # wastage at the same corrected FIFO landed cost.
                    for move in lot.sku_transfers_out.filter(is_reversed=False).select_related("destination_lot"):
                        dest_lot = move.destination_lot
                        dest_lot.unit_cost = landed_unit_cost
                        dest_lot.supplier = supplier
                        dest_lot.notes = (
                            f"Reclassified from purchase #{purchase.id} / lot {lot.lot_code} | "
                            f"corrected FIFO Rs {landed_unit_cost:.6f} at {stamp}"
                        )
                        dest_lot.save(update_fields=["unit_cost", "supplier", "notes"])
                        revalue_writeoffs_for_lot(
                            lot=dest_lot, new_unit_cost=landed_unit_cost, actor=request.user
                        )
                        for allocation in dest_lot.sale_allocations.all():
                            allocation.unit_cost = landed_unit_cost
                            allocation.cogs_amount = money(Decimal(allocation.quantity) * landed_unit_cost)
                            allocation.save(update_fields=["unit_cost", "cogs_amount"])
                            affected_sale_item_ids.add(allocation.sale_item_id)

                    for allocation in lot.sale_allocations.all():
                        allocation.unit_cost = landed_unit_cost
                        allocation.cogs_amount = money(Decimal(allocation.quantity) * landed_unit_cost)
                        allocation.save(update_fields=["unit_cost", "cogs_amount"])
                        affected_sale_item_ids.add(allocation.sale_item_id)

                affected_sale_ids = set()
                for sale_item in EggPOSSaleItem.objects.filter(
                    id__in=affected_sale_item_ids
                ).prefetch_related("lot_allocations"):
                    sale_item.cogs_amount = money(
                        sum((Decimal(a.cogs_amount or 0) for a in sale_item.lot_allocations.all()), ZERO)
                    )
                    sale_item.save(update_fields=["cogs_amount"])
                    affected_sale_ids.add(sale_item.sale_id)

                for sale in EggPOSSale.objects.filter(id__in=affected_sale_ids).prefetch_related("items"):
                    sale.cogs_total = money(
                        sum((Decimal(item.cogs_amount or 0) for item in sale.items.all()), ZERO)
                    )
                    sale.profit_total = money(Decimal(sale.net_total or 0) - sale.cogs_total)
                    sale.save(update_fields=["cogs_total", "profit_total"])
                    sync_sale_invoice(sale)
                    _refresh_unpaid_commissions_for_date(sale.created_by, sale.sale_date)

                sync_purchase(purchase)

            messages.success(
                request,
                f"Purchase #{purchase.id} corrected: base cost Rs {old_base:,.2f} → "
                f"Rs {new_base:,.2f}; landed inventory Rs {new_landed:,.2f}.",
            )
            return redirect("egg_pos_purchase_list")
        except Exception as error:
            messages.error(request, str(error))

    return render(request, "api/egg_pos_purchase_edit.html", {
        "purchase": purchase,
        "items": items,
        "suppliers": suppliers_qs,
        "transport_methods": EggPOSPurchase.TRANSPORT_PAYMENT_CHOICES,
    })


# RAYNOOR_PURCHASE_SKU_TRANSFER_V1: transferred FIFO lots are revalued with their source purchase.

@login_required
@require_http_methods(["GET", "POST"])
def farm_transfer(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can transfer farm eggs.")

    batches = list(
        Batch.objects.filter(
            shed__shed_type="layer",
            is_active=True,
            status="active",
        ).select_related("shed").order_by("-start_date", "-id")
    )
    for batch in batches:
        batch.pos_stock = farm_egg_stock(batch)
    products_qs = EggPOSProduct.objects.filter(is_active=True).order_by("name")

    if request.method == "POST":
        try:
            batch = get_object_or_404(
                Batch.objects.select_related("shed"),
                pk=request.POST.get("batch"),
                shed__shed_type="layer",
                is_active=True,
                status="active",
            )
            transfer_date = _parse_date(request.POST.get("transfer_date"), "Transfer date")
            due_raw = (request.POST.get("payment_due_date") or "").strip()
            payment_due_date = _parse_date(due_raw, "Payment due date") if due_raw else None
            if payment_due_date and payment_due_date < transfer_date:
                raise ValueError("Payment due date cannot be before the transfer date.")

            transport_cost = _parse_money(request.POST.get("transport_cost") or "0", "Transport cost", allow_zero=True)
            transport_method = (request.POST.get("transport_payment_method") or "cash").strip()
            valid_transport_methods = {value for value, _ in EggPOSFarmTransfer.TRANSPORT_PAYMENT_CHOICES}
            if transport_method not in valid_transport_methods:
                raise ValueError("Select a valid transport payment source.")

            product_ids = request.POST.getlist("product_id")
            quantities = request.POST.getlist("quantity")
            costs = request.POST.getlist("unit_cost")
            line_totals = request.POST.getlist("line_total_cost")

            rows = []
            total_qty = 0
            total_value = ZERO
            for index, product_id in enumerate(product_ids):
                if not product_id:
                    continue
                product = get_object_or_404(EggPOSProduct, pk=product_id, is_active=True)
                if not product.is_egg:
                    raise ValueError('Farm Egg Management transfers are for eggs only.')
                qty = _parse_positive_int(
                    quantities[index] if index < len(quantities) else None,
                    "Quantity",
                )
                unit_raw = (costs[index] if index < len(costs) else "") or ""
                total_raw = (line_totals[index] if index < len(line_totals) else "") or ""
                if str(total_raw).strip():
                    line_cost = _parse_money(total_raw, "Line transfer cost")
                    unit_cost = (Decimal(line_cost) / Decimal(qty)).quantize(UNIT_COST_QUANT)
                else:
                    unit_cost = _parse_unit_cost(unit_raw, "Farm transfer rate")
                rows.append((product, qty, unit_cost))
                total_qty += qty
                total_value += Decimal(qty) * unit_cost

            if not rows:
                raise ValueError("Add at least one product grading row.")

            position = farm_egg_stock(batch)
            if total_qty > position["available"]:
                raise ValueError(
                    f"Only {position['available']} farm eggs are available for POS transfer; "
                    f"{total_qty} requested."
                )

            transport_per_egg = (
                (Decimal(transport_cost) / Decimal(total_qty)).quantize(UNIT_COST_QUANT)
                if total_qty and transport_cost > ZERO else Decimal("0.000000")
            )

            with transaction.atomic():
                transfer = EggPOSFarmTransfer.objects.create(
                    batch=batch,
                    transfer_date=transfer_date,
                    payment_due_date=payment_due_date,
                    transport_cost=transport_cost,
                    transport_payment_method=transport_method,
                    notes=(request.POST.get("notes") or "").strip(),
                    created_by=request.user,
                )
                transfer.transfer_number = f"RNET-{transfer.id:05d}"
                transfer.save(update_fields=["transfer_number"])

                for number, (product, qty, unit_cost) in enumerate(rows, start=1):
                    item = EggPOSFarmTransferItem.objects.create(
                        transfer=transfer,
                        product=product,
                        quantity=qty,
                        unit_cost=unit_cost,
                    )
                    landed_unit_cost = (Decimal(unit_cost) + transport_per_egg).quantize(UNIT_COST_QUANT)
                    lot = EggPOSInventoryLot.objects.create(
                        product=product,
                        source_type="farm",
                        farm_batch=batch,
                        farm_transfer=transfer,
                        lot_code=make_lot_code("RN", transfer.id, number),
                        received_date=transfer_date,
                        quantity_received=qty,
                        quantity_remaining=qty,
                        unit_cost=landed_unit_cost,
                        notes=(
                            f"RayNoor internal transfer {transfer.transfer_number} | "
                            f"Base Rs {unit_cost:.4f}/egg + transport Rs {transport_per_egg:.4f}/egg"
                        ),
                    )
                    item.lot = lot
                    item.save(update_fields=["lot"])
                sync_farm_transfer(transfer)

            messages.success(
                request,
                f"{transfer.transfer_number} created: {total_qty} eggs, "
                f"Rs {money(total_value):,.2f} payable to RayNoor Egg Production; "
                f"Rs {transport_cost:,.2f} transport included in FIFO landed cost.",
            )
            return redirect("egg_pos_farm_transfer_detail", transfer_id=transfer.id)
        except Exception as error:
            messages.error(request, str(error))

    all_transfers = list(
        EggPOSFarmTransfer.objects
        .filter(is_voided=False)
        .select_related("batch", "batch__shed", "created_by")
        .prefetch_related("items__product", "payments")
        .order_by("-transfer_date", "-id")
    )
    transfers = all_transfers[:40]
    total_transfer_value = money(sum((Decimal(t.total_amount or 0) for t in all_transfers), ZERO))
    total_paid = money(sum((Decimal(t.amount_paid or 0) for t in all_transfers), ZERO))
    total_outstanding = money(sum((Decimal(t.balance_due or 0) for t in all_transfers), ZERO))
    outstanding_count = sum(1 for t in all_transfers if t.balance_due > ZERO)

    return render(request, "api/egg_pos_farm_transfer.html", {
        "batches": batches,
        "products": products_qs,
        "today": timezone.localdate(),
        "transfers": transfers,
        "total_transfer_value": total_transfer_value,
        "total_paid": total_paid,
        "total_outstanding": total_outstanding,
        "outstanding_count": outstanding_count,
        "transport_methods": EggPOSFarmTransfer.TRANSPORT_PAYMENT_CHOICES,
    })


@login_required
def farm_transfer_detail(request, transfer_id):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can view internal supplier balances.")

    transfer = get_object_or_404(
        EggPOSFarmTransfer.objects
        .select_related("batch", "batch__shed", "created_by")
        .prefetch_related("items__product", "payments__recorded_by"),
        pk=transfer_id,
    )
    editable, edit_reason = _farm_transfer_is_editable(transfer)
    return render(request, "api/egg_pos_farm_transfer_detail.html", {
        "transfer": transfer,
        "transfer_editable": editable,
        "transfer_edit_reason": edit_reason,
        "payment_methods": EggPOSFarmTransferPayment.PAYMENT_METHOD_CHOICES,
        "today": timezone.localdate(),
    })


@login_required
@require_POST
def record_farm_transfer_payment(request, transfer_id):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can record internal supplier payments.")

    transfer = get_object_or_404(
        EggPOSFarmTransfer.objects.prefetch_related("items", "payments"),
        pk=transfer_id,
    )
    try:
        if transfer.is_voided:
            raise ValueError("A voided transfer cannot receive payments.")
        balance = money(transfer.balance_due)
        if balance <= ZERO:
            raise ValueError("This internal transfer is already paid in full.")

        amount = _parse_money(request.POST.get("amount"), "Payment amount")
        if amount > balance:
            raise ValueError(f"Payment cannot exceed balance due Rs {balance:,.2f}.")

        method = request.POST.get("payment_method") or "bank_transfer"
        valid_methods = {value for value, _ in EggPOSFarmTransferPayment.PAYMENT_METHOD_CHOICES}
        if method not in valid_methods:
            raise ValueError("Select a valid payment method.")

        payment_date = _parse_date(request.POST.get("payment_date"), "Payment date")
        payment = EggPOSFarmTransferPayment.objects.create(
            transfer=transfer,
            payment_date=payment_date,
            amount=amount,
            payment_method=method,
            reference=(request.POST.get("reference") or "").strip(),
            notes=(request.POST.get("notes") or "").strip(),
            recorded_by=request.user,
        )
        sync_farm_transfer_payment(payment)
        messages.success(
            request,
            f"Payment Rs {amount:,.2f} recorded against {transfer.transfer_number}.",
        )
    except Exception as error:
        messages.error(request, str(error))

    return redirect("egg_pos_farm_transfer_detail", transfer_id=transfer.id)


@login_required
@require_POST
def add_customer(request):
    """Allow every active Egg POS seller to create a customer from checkout."""
    if not can_sell(request.user):
        return JsonResponse({"ok": False, "error": "You do not have Egg POS sale access."}, status=403)

    name = (request.POST.get("name") or "").strip()
    company_name = (request.POST.get("company_name") or "").strip()
    phone = (request.POST.get("phone") or "").strip()
    address = (request.POST.get("address") or "").strip()

    if not name:
        return JsonResponse({"ok": False, "error": "Customer name is required."}, status=400)

    customer = EggPOSCustomer.objects.create(
        name=name,
        company_name=company_name,
        phone=phone,
        address=address,
        created_by=request.user,
    )

    return JsonResponse({
        "ok": True,
        "customer": {
            "id": customer.id,
            "name": customer.name,
            "company_name": customer.company_name,
            "phone": customer.phone,
            "address": customer.address,
            "label": customer.display_label,
        },
    })


def _return_to_prebooking_register(raw_id):
    """Keep completed/cancelled records visible after a stale conversion link."""
    path = reverse("egg_pos_manual_prebookings")
    try:
        booking_id = int(raw_id)
    except (TypeError, ValueError):
        booking_id = 0
    if 0 < booking_id <= 9223372036854775807:
        return redirect(f"{path}?status=all&q=RNPRE-{booking_id:06d}#booking-{booking_id}")
    return redirect(f"{path}?status=all")


@login_required
@require_http_methods(["GET", "POST"])
def new_sale(request):
    if not can_sell(request.user):
        return _deny(request)

    from api.services.egg_pos_mixed_sources import source_products
    products_qs = list(EggPOSProduct.objects.filter(is_active=True, selling_product__isnull=True).order_by("name"))
    source_choices = {}
    for product in products_qs:
        product.pos_stock = available_product_stock(product)
        choices = list(source_products(product.id))
        for source in choices:
            source.stock_on_hand = int(EggPOSInventoryLot.objects.filter(
                product=source, quantity_remaining__gt=0, received_date__lte=timezone.localdate(),
            ).filter(Q(expiry_date__isnull=True) | Q(expiry_date__gte=timezone.localdate())).aggregate(
                n=Sum('quantity_remaining'))['n'] or 0)
        source_choices[str(product.id)] = [{'id': p.id, 'sku': p.sku,
            'stock': p.stock_on_hand, 'name': p.name} for p in choices]


    customers_qs = list(
        EggPOSCustomer.objects.filter(is_active=True)
        .order_by("name", "company_name", "id")
    )

    selected_customer_id = None
    selected_customer_raw = (request.GET.get("customer") or "").strip()
    if selected_customer_raw:
        try:
            selected_customer_id = int(selected_customer_raw)
            if not any(customer.id == selected_customer_id for customer in customers_qs):
                selected_customer_id = None
        except (TypeError, ValueError):
            selected_customer_id = None

    # PREBOOK_UPGRADE_20261103: Admin-only, read-only POS draft prefill.
    prebooking_prefill = None
    if request.method == "GET" and request.GET.get("prebooking"):
        from api.services.egg_pos_prebooking_sale import prefill_for_sale
        try:
            prebooking_prefill = prefill_for_sale(request.user, request.GET["prebooking"], customers_qs)
        except ValidationError as error:
            messages.warning(request, " ".join(error.messages))
            return _return_to_prebooking_register(request.GET["prebooking"])
        if prebooking_prefill["customer_id"]:
            selected_customer_id = prebooking_prefill["customer_id"]

    if request.method == "POST":
        try:
            sale_date = _parse_date(request.POST.get("sale_date"), "Sale date")
            product_ids = request.POST.getlist("product_id")
            quantities = request.POST.getlist("quantity")
            prices = request.POST.getlist("unit_price")
            sale_units = request.POST.getlist("sale_unit")
            unit_counts = request.POST.getlist("unit_count")
            unit_rates = request.POST.getlist("unit_rate")
            source_allocations = request.POST.getlist("source_allocations")

            unit_sizes = {"egg": 1, "jar": 1, "dozen": 12, "tray": 30, "crate": 360}
            rows = []
            requested_by_product = {}

            for index, product_id in enumerate(product_ids):
                if not product_id:
                    continue

                product = get_object_or_404(EggPOSProduct, pk=product_id, is_active=True)

                # New pack-aware form. The inventory quantity is converted to eggs,
                # while the entered pack rate is preserved exactly for the invoice.
                sale_unit = (sale_units[index] if index < len(sale_units) else "").strip().lower()
                if sale_unit in unit_sizes:
                    if product.is_egg and sale_unit == 'jar':
                        raise ValueError(f'{product.name} is sold in eggs, not jars.')
                    if not product.is_egg and sale_unit != 'jar':
                        raise ValueError(f'{product.name} must be sold by sealed jar.')
                    unit_size = unit_sizes[sale_unit]
                    unit_count = _parse_positive_int(
                        unit_counts[index] if index < len(unit_counts) else None,
                        "Pack quantity",
                    )
                    unit_rate = _parse_money(
                        unit_rates[index] if index < len(unit_rates) else None,
                        "Sale rate",
                    )
                    qty = unit_count * unit_size
                    line_total = money(Decimal(unit_count) * unit_rate)
                    # Keep the legacy per-egg field populated for compatibility.
                    unit_price = (line_total / Decimal(qty)).quantize(Decimal("0.01"))
                else:
                    # Backward-compatible fallback for older cached forms.
                    sale_unit = "egg"
                    unit_size = 1
                    qty = _parse_positive_int(
                        quantities[index] if index < len(quantities) else None,
                        "Quantity",
                    )
                    unit_count = qty
                    unit_price = _parse_money(
                        prices[index] if index < len(prices) else None,
                        "Sale price",
                    )
                    unit_rate = unit_price
                    line_total = money(Decimal(qty) * unit_price)

                if not product.is_egg and sale_unit != 'jar':
                    raise ValueError(f'{product.name} must be sold by jar.')
                from api.services.egg_pos_mixed_sources import source_ids
                sku_ids = source_ids(product.pk)
                if len(sku_ids) > 1:
                    import json
                    raw_mix = source_allocations[index] if index < len(source_allocations) else ''
                    try:
                        mix = json.loads(raw_mix) if raw_mix else {}
                        mix = {int(k): int(v) for k, v in mix.items() if int(v) != 0}
                    except (TypeError, ValueError, AttributeError):
                        raise ValueError(f'Provide the manual source mix for {product.name}.')
                    if any(v < 0 for v in mix.values()) or set(mix) - set(sku_ids) or sum(mix.values()) != qty:
                        raise ValueError(f'{product.name}: farm/outside eggs must add up to {qty}.')
                else:
                    mix = None
                rows.append((
                    product, qty, unit_price, sale_unit, unit_count,
                    unit_size, unit_rate, line_total, mix,
                ))
                if product.id not in requested_by_product:
                    requested_by_product[product.id] = {"product": product, "qty": 0}
                requested_by_product[product.id]["qty"] += qty

            if not rows:
                raise ValueError("Add at least one sale item.")

            # Pre-check combined quantities because the same egg product may appear
            # on multiple invoice lines (e.g. 1 crate + 2 trays + 6 loose eggs).
            for requested in requested_by_product.values():
                product = requested["product"]
                qty = requested["qty"]
                stock = available_product_stock(product, sale_date)
                if stock <= 0:
                    raise ValueError(f"{product.name} is out of stock. Sale was not created.")
                if qty > stock:
                    raise ValueError(
                        f"Only {stock} {product.name} eggs are available for this sale date; "
                        f"this invoice requests {qty}."
                    )

            subtotal = money(sum((row[7] for row in rows), ZERO))
            discount = _parse_money(
                request.POST.get("discount_amount") or "0",
                "Discount",
                allow_zero=True,
            )
            if discount > subtotal:
                raise ValueError("Discount cannot exceed the sale subtotal.")
            net_total = money(subtotal - discount)

            payment_type = (request.POST.get("payment_type") or "full").lower()
            if payment_type not in {"full", "partial", "credit"}:
                raise ValueError("Select a valid payment type.")

            payment_method = request.POST.get("payment_method") or "cash"
            valid_methods = {value for value, _ in EggPOSSalePayment.PAYMENT_METHOD_CHOICES}
            if payment_method not in valid_methods:
                raise ValueError("Select a valid payment method.")

            if payment_type == "full":
                amount_received = net_total
            elif payment_type == "partial":
                amount_received = _parse_money(
                    request.POST.get("amount_received") or "0",
                    "Amount received",
                )
                if amount_received >= net_total:
                    raise ValueError("Partial payment must be less than the net sale.")
            else:
                amount_received = ZERO

            balance_due = money(net_total - amount_received)

            customer = None
            customer_id = (request.POST.get("customer_id") or "").strip()
            if customer_id:
                customer = get_object_or_404(
                    EggPOSCustomer,
                    pk=customer_id,
                    is_active=True,
                )

            # Backward-compatible fallback for an older sale form.
            customer_name = (request.POST.get("customer_name") or "").strip()
            customer_phone = (request.POST.get("customer_phone") or "").strip()
            if customer:
                customer_name = customer.name
                customer_phone = customer.phone

            if balance_due > ZERO and not customer and not customer_name:
                raise ValueError(
                    "Select or add a customer for Partial or Credit sales."
                )

            due_raw = (request.POST.get("credit_due_date") or "").strip()
            due_date = _parse_date(due_raw, "Credit due date") if due_raw else None
            if due_date and due_date < sale_date:
                raise ValueError("Credit due date cannot be before the sale date.")

            with transaction.atomic():
                # PREBOOK_UPGRADE_20261103: Lock BEFORE inventory so two browser
                # tabs cannot issue two invoices for the same confirmed booking.
                prebooking_sale = None
                if request.POST.get("prebooking_id"):
                    from api.services.egg_pos_prebooking_sale import lock_confirmed_for_sale
                    prebooking_sale = lock_confirmed_for_sale(request.user, request.POST["prebooking_id"])
                    if payment_type in ("full", "partial") and request.POST.get("confirm_payment_received") != "yes":
                        raise ValueError("Confirm money actually received for this social pre-booking, or select Full Credit. No invoice saved.")
                # CRITICAL STOCK GUARD:
                # lock the actual inventory lots and re-check stock BEFORE the
                # sale/invoice is created. This prevents zero-stock sales and
                # two staff users selling the same last eggs simultaneously.
                for requested in requested_by_product.values():
                    product = requested["product"]
                    qty = requested["qty"]
                    from api.services.egg_pos_mixed_sources import source_ids
                    locked_lots = list(
                        EggPOSInventoryLot.objects.select_for_update()
                        .filter(
                            product_id__in=source_ids(product.id),
                            quantity_remaining__gt=0,
                            received_date__lte=sale_date,
                        )
                        .filter(
                            Q(expiry_date__isnull=True)
                            | Q(expiry_date__gte=sale_date)
                        )
                        .order_by("received_date", "id")
                    )
                    from api.services.online_shop import reserved_quantity
                    locked_available = max(0, sum(
                        int(lot.quantity_remaining or 0)
                        for lot in locked_lots
                    ) - reserved_quantity(product.id))
                    if locked_available <= 0:
                        raise ValueError(
                            f"{product.name} is out of stock. Sale was not created."
                        )
                    if qty > locked_available:
                        raise ValueError(
                            f"Only {locked_available} {product.name} eggs are available now; "
                            f"this invoice requests {qty}. Stock changed before checkout, "
                            "so the sale was not created."
                        )

                sale = EggPOSSale.objects.create(
                    sale_date=sale_date,
                    customer=customer,
                    customer_name=customer_name,
                    customer_phone=customer_phone,
                    payment_method="credit" if payment_type == "credit" else payment_method,
                    credit_due_date=due_date,
                    discount_amount=discount,
                    subtotal=subtotal,
                    net_total=net_total,
                    notes=((f"Manual pre-booking {prebooking_sale.booking_number} from {prebooking_sale.get_channel_display()}. " if prebooking_sale else "") + (request.POST.get("notes") or "").strip())[:2000],
                    created_by=request.user,
                )
                sale.sale_number = f"RNE-{sale.id:05d}"
                sale.save(update_fields=["sale_number"])

                cogs_total = ZERO
                for (
                    product, qty, unit_price, sale_unit, unit_count,
                    unit_size, unit_rate, line_total, mix,
                ) in rows:
                    item = EggPOSSaleItem.objects.create(
                        sale=sale,
                        product=product,
                        quantity=qty,
                        sale_unit=sale_unit,
                        unit_count=unit_count,
                        unit_size=unit_size,
                        unit_rate=unit_rate,
                        unit_price=unit_price,
                        line_total=line_total,
                    )
                    if mix is None:
                        cogs_total += allocate_fifo_to_sale_item(item, sale.sale_date)
                    else:
                        from api.services.egg_pos_mixed_sources import allocate_selected_sources
                        cogs_total += allocate_selected_sources(item, sale.sale_date, mix)

                sale.cogs_total = money(cogs_total)
                sale.profit_total = money(sale.net_total - sale.cogs_total)
                sale.save(update_fields=["cogs_total", "profit_total"])
                sync_sale_invoice(sale)

                if amount_received > ZERO:
                    payment = EggPOSSalePayment.objects.create(
                        sale=sale,
                        payment_date=sale.sale_date,
                        amount=amount_received,
                        payment_method=payment_method,
                        notes="Payment received at checkout.",
                        recorded_by=request.user,
                    )
                    sync_sale_payment(payment)

                if prebooking_sale:
                    # Same atomic transaction as FIFO and POS accounting.
                    from api.services.egg_pos_prebooking_sale import complete_with_sale
                    complete_with_sale(prebooking_sale, sale, request.user)

                # RAYNOOR_REPEAT_CUSTOMER_SOURCES_V1: save source AFTER actual invoice creation, in same DB transaction.
                from api.services.egg_pos_marketing import record_marketing_sale
                record_marketing_sale(sale, prebooking_sale,
                                      (request.POST.get("order_source") or "direct").strip(), request.user)

            messages.success(
                request,
                f"Sale {sale.sale_number} completed. Balance due Rs {balance_due:,.2f}.",
            )
            return redirect("egg_pos_sale_invoice", sale_id=sale.id)

        except Exception as error:
            messages.error(request, str(error))
            # Always refresh displayed stock after a rejected checkout.
            for product in products_qs:
                product.pos_stock = available_product_stock(product)
            if request.POST.get("prebooking_id"):
                try:
                    from api.services.egg_pos_prebooking_sale import prefill_for_sale
                    prebooking_prefill = prefill_for_sale(request.user, request.POST["prebooking_id"], customers_qs)
                    if prebooking_prefill["customer_id"]:
                        selected_customer_id = prebooking_prefill["customer_id"]
                except ValidationError as booking_error:
                    # Never silently turn a stale booking conversion into a normal sale.
                    messages.warning(request, " ".join(booking_error.messages))
                    return _return_to_prebooking_register(request.POST["prebooking_id"])
                except Exception:
                    # Preserve the original error, but do not present an unlinked sale form.
                    return _return_to_prebooking_register(request.POST["prebooking_id"])

    return render(request, "api/egg_pos_sale_new.html", {
        "products": products_qs,
        "customers": customers_qs,
        "selected_customer_id": selected_customer_id,
        "payment_methods": EggPOSSalePayment.PAYMENT_METHOD_CHOICES,
        "today": timezone.localdate(),
        "prebooking_prefill": prebooking_prefill,
        "source_choices": source_choices,
    })


@login_required
@require_http_methods(["GET", "POST"])
def customers(request):
    """
    Shared Egg POS customer directory.

    Both sales staff and management can see customer contact details and the
    customer's overall outstanding balance. Sales staff do NOT get another
    salesperson's invoice detail; their invoice rows remain limited to sales
    created by their own login.
    """
    if not can_sell(request.user):
        return _deny(request)

    if request.method == "POST":
        try:
            name = (request.POST.get("name") or "").strip()
            company_name = (request.POST.get("company_name") or "").strip()
            phone = (request.POST.get("phone") or "").strip()
            address = (request.POST.get("address") or "").strip()
            notes = (request.POST.get("notes") or "").strip()

            if not name:
                raise ValueError("Customer name is required.")

            customer = EggPOSCustomer.objects.create(
                name=name,
                company_name=company_name,
                phone=phone,
                address=address,
                notes=notes,
                created_by=request.user,
            )
            messages.success(request, f"Customer {customer.display_label} added.")
            return redirect("egg_pos_customer_detail", customer_id=customer.id)

        except Exception as error:
            messages.error(request, str(error))

    q = (request.GET.get("q") or "").strip()
    balance_filter = (request.GET.get("balance") or "all").strip().lower()
    if balance_filter not in {"all", "outstanding", "clear"}:
        balance_filter = "all"

    manage = can_manage(request.user)

    all_customers = list(
        EggPOSCustomer.objects.filter(is_active=True)
        .prefetch_related("sales__payments")
        .order_by("name", "company_name", "id")
    )

    all_rows = [
        _customer_row(customer, request.user, manage)
        for customer in all_customers
    ]

    total_customer_count = len(all_rows)
    customers_with_balance = sum(
        1
        for row in all_rows
        if row["overall"]["outstanding"] > ZERO
    )
    total_outstanding = money(
        sum(
            (row["overall"]["outstanding"] for row in all_rows),
            ZERO,
        )
    )

    rows = all_rows

    if q:
        q_lower = q.lower()
        rows = [
            row
            for row in rows
            if q_lower in (row["customer"].name or "").lower()
            or q_lower in (row["customer"].company_name or "").lower()
            or q_lower in (row["customer"].phone or "").lower()
        ]

    if balance_filter == "outstanding":
        rows = [
            row
            for row in rows
            if row["overall"]["outstanding"] > ZERO
        ]
    elif balance_filter == "clear":
        rows = [
            row
            for row in rows
            if row["overall"]["outstanding"] <= ZERO
        ]

    return render(request, "api/egg_pos_customers.html", {
        "rows": rows,
        "q": q,
        "balance_filter": balance_filter,
        "total_customer_count": total_customer_count,
        "customers_with_balance": customers_with_balance,
        "total_outstanding": total_outstanding,
        "can_manage_pos": manage,
    })


@login_required
@require_http_methods(["GET", "POST"])
def customer_detail(request, customer_id):
    if not can_sell(request.user):
        return _deny(request)

    customer = get_object_or_404(
        EggPOSCustomer.objects.prefetch_related(
            "sales__payments__recorded_by",
            "sales__items__product",
        ),
        pk=customer_id,
        is_active=True,
    )

    manage = can_manage(request.user)
    can_create_prebooking = bool(request.user.is_superuser or (request.user.is_staff and manage))

    if request.method == "POST":
        if not manage:
            return _deny(request, "Only POS management can update customer details.")
        try:
            name = (request.POST.get("name") or "").strip()
            phone = (request.POST.get("phone") or "").strip()
            company_name = (request.POST.get("company_name") or "").strip()
            address = (request.POST.get("address") or "").strip()
            notes = (request.POST.get("notes") or "").strip()
            if not name or len(name) > 150:
                raise ValueError("Enter a customer name (maximum 150 characters).")
            if len(company_name) > 150 or len(phone) > 40:
                raise ValueError("Company name or phone number is too long.")
            if phone:
                digits = ''.join(c for c in phone if c.isdigit())
                if not (10 <= len(digits) <= 15) or not all(c.isdigit() or c in '+ -()' for c in phone):
                    raise ValueError("Enter a valid customer phone number, for example 03001234567.")
            if len(address) > 2000 or len(notes) > 2000:
                raise ValueError("Address or notes must be at most 2,000 characters.")
            with transaction.atomic():
                locked = EggPOSCustomer.objects.select_for_update().get(pk=customer.pk, is_active=True)
                locked.name, locked.phone, locked.company_name = name, phone, company_name
                locked.address, locked.notes = address, notes
                locked.save(update_fields=["name", "phone", "company_name", "address", "notes", "updated_at"])
            messages.success(request, "Customer details updated; existing invoices and ledger are unchanged.")
            return redirect("egg_pos_customer_detail", customer_id=customer.id)
        except ValueError as exc:
            messages.error(request, str(exc))
            return redirect("egg_pos_customer_detail", customer_id=customer.id)

    all_sales = list(customer.sales.filter(is_reversed=False))
    overall = _customer_sales_totals(all_sales)

    if manage:
        visible_sales = all_sales
    else:
        visible_sales = [
            sale
            for sale in all_sales
            if sale.created_by_id == request.user.id
        ]

    visible_sales.sort(
        key=lambda sale: (sale.sale_date, sale.id),
        reverse=True,
    )
    visible = _customer_sales_totals(visible_sales)

    return render(request, "api/egg_pos_customer_detail.html", {
        "customer": customer,
        "overall": overall,
        "visible": visible,
        "sales": visible_sales,
        "can_manage_pos": manage,
        "can_create_prebooking": can_create_prebooking,
        "customer_bookings": list(customer.manual_prebookings.order_by("-created_at")[:10]),
    })


@login_required
def sales(request):
    if not can_sell(request.user):
        return _deny(request)

    manage = can_manage(request.user)
    source = request.GET.get("source", "all")
    if source not in ("all", "online", "counter"):
        source = "all"

    # A POS invoice is linked to at most one online order. Prefetching its
    # reverse OneToOne relation prevents a per-row lookup for the RNWEB number.
    qs = EggPOSSale.objects.select_related("created_by", "online_order").prefetch_related(
        "items__product", "payments"
    )
    if not manage:
        qs = qs.filter(created_by=request.user)
    if source == "online":
        qs = qs.filter(online_order__isnull=False)
    elif source == "counter":
        qs = qs.filter(online_order__isnull=True)

    context = {
        "sales": qs.order_by("-sale_date", "-id")[:200],
        "can_manage_pos": manage,
        "can_access_online_orders": _invoice_admin(request),
        "source": source,
    }
    if manage:
        # Online orders exist before POS invoicing. Count orders separately
        # from POS invoices so placed/cancelled/awaiting orders remain visible.
        context.update({
            "online_orders_placed": OnlineOrder.objects.count(),
            "online_orders_active": OnlineOrder.objects.filter(status__in=(
                OnlineOrder.RESERVED, OnlineOrder.CONFIRMED,
                OnlineOrder.PACKED, OnlineOrder.DISPATCHED,
            )).count(),
            "online_orders_invoiced": OnlineOrder.objects.filter(
                pos_sale__isnull=False
            ).count(),
        })
    # RAYNOOR_POS_SALES_SOURCE_COLUMN_V1
    # Only use an actual, completed manual pre-booking linked to this POS
    # invoice. An invoice entered directly has no verified social origin.
    from api.models.egg_pos_prebooking import EggPOSManualPrebooking, CHANNELS

    displayed_sales = list(context["sales"])
    sale_refs = [s.sale_number for s in displayed_sales if s.sale_number]
    prebook_sources = {}
    if sale_refs:
        for invoice_ref, channel in EggPOSManualPrebooking.objects.filter(
            status="completed", invoice_reference__in=sale_refs
        ).values_list("invoice_reference", "channel"):
            prebook_sources.setdefault(invoice_ref, []).append(channel)

    labels = dict(CHANNELS)
    for sale in displayed_sales:
        if getattr(sale, "online_order", None) is not None:
            sale.raynoor_origin_label = "Website"
            sale.raynoor_origin_key = "website"
        else:
            matches = prebook_sources.get(sale.sale_number, [])
            if len(matches) == 1 and matches[0] in labels:
                sale.raynoor_origin_label = labels[matches[0]]
                sale.raynoor_origin_key = matches[0]
            elif len(matches) > 1:
                # Do not silently attribute one sale to multiple enquiries.
                sale.raynoor_origin_label = "Multiple bookings"
                sale.raynoor_origin_key = "ambiguous"
            else:
                sale.raynoor_origin_label = "Direct / Unattributed"
                sale.raynoor_origin_key = "direct"
    context["sales"] = displayed_sales
    # Customer acquisition is separate from this invoice's order source.
    from api.services.egg_pos_marketing import decorate_sales, acquisition_report
    context["sales"] = decorate_sales(context["sales"])
    if manage:
        context["marketing_acquisition_report"] = acquisition_report()
        # RAYNOOR_CHANNEL_REPORTS_V2: read-only, all-time reporting.
        from api.services.egg_pos_channel_reports import order_source_report, repeat_customer_report
        (context["marketing_order_source_report"],
         context["marketing_order_source_total"]) = order_source_report()
        context["marketing_repeat_report"] = repeat_customer_report()
    return render(request, "api/egg_pos_sales.html", context)

def _invoice_admin(request):
    """Business POS managers are not Django administrators."""
    u = request.user
    return bool(u.is_authenticated and u.is_active and (u.is_superuser or u.is_staff))


def _verify_invoice_admin_password(request):
    """Require re-auth for each correction. Never store submitted credentials."""
    if not _invoice_admin(request):
        return False
    key = f"eggpos:admin-auth:{request.user.pk}"
    failures = cache.get(key, 0)
    if failures >= 5:
        messages.error(request, "Too many password attempts. Try again in 15 minutes.")
        return False
    password = request.POST.get("admin_password") or ""
    verified = authenticate(request, username=request.user.get_username(), password=password)
    if verified is None or verified.pk != request.user.pk or not _invoice_admin(request):
        cache.set(key, failures + 1, 15 * 60)
        messages.error(request, "Admin password incorrect. No invoice changes were made.")
        return False
    cache.delete(key)
    return True


@login_required
def sale_detail(request, sale_id):
    if not can_sell(request.user):
        return _deny(request)
    sale = get_object_or_404(
        EggPOSSale.objects.select_related("created_by")
        .prefetch_related("items__product", "items__lot_allocations__lot", "payments__recorded_by"),
        pk=sale_id,
    )
    if not can_manage(request.user) and sale.created_by_id != request.user.id:
        return _deny(request, "You can only view Egg POS sales created by your login.")
    is_admin_user = _invoice_admin(request)
    return render(request, "api/egg_pos_sale_detail.html", {
        "sale": sale,
        "can_manage_pos": can_manage(request.user),
        "can_correct_invoice": is_admin_user,
        "correction_history": list(sale.correction_history.select_related("admin")[:10]) if is_admin_user else [],
        "payment_methods": EggPOSSalePayment.PAYMENT_METHOD_CHOICES,
        "today": timezone.localdate(),
    })


@login_required
@require_http_methods(["GET", "POST"])
def edit_pos_sale(request, sale_id):
    if not _invoice_admin(request):
        return _deny(request, "Only an administrator can edit invoices.")
    sale = get_object_or_404(EggPOSSale.objects.prefetch_related("items__product", "payments"), pk=sale_id)
    if sale.is_reversed:
        messages.error(request, "Restore the reversed invoice before editing it.")
        return redirect("egg_pos_sale_detail", sale_id=sale_id)
    if request.method == "POST":
        if not _verify_invoice_admin_password(request):
            return redirect("egg_pos_edit_sale", sale_id=sale_id)
        try:
            names = ("item_id", "product_id", "sale_unit", "unit_count", "unit_rate")
            columns = {key: request.POST.getlist(key) for key in names}
            sizes = {len(values) for values in columns.values()}
            if len(sizes) != 1:
                raise ValueError("Submitted invoice rows do not match. Reload and try again.")
            rows = [dict(zip(names, values)) for values in zip(*(columns[key] for key in names))]
            edit_invoice(sale.pk, request.user, rows, request.POST.get("discount_amount"),
                         (request.POST.get("reason") or "").strip())
            messages.success(request, f"{sale.sale_number} updated. FIFO stock, invoice and profit recalculated; payments unchanged.")
            return redirect("egg_pos_sale_detail", sale_id=sale.pk)
        except (ValueError, ArithmeticError) as error:
            messages.error(request, str(error))
    # Legacy invoices stored loose-egg quantities before unit_count was introduced.
    # Show the actual original quantity/rate instead of its old default of 1.
    size_by_unit = {"egg": 1, "jar": 1, "dozen": 12, "tray": 30, "crate": 360}
    for item in sale.items.all():
        unit_size = size_by_unit.get(item.sale_unit, 1)
        count = int(item.unit_count or 0)
        item.edit_sale_unit = item.sale_unit
        if count * unit_size != item.quantity:
            if item.quantity % unit_size:
                item.edit_sale_unit = "egg"
                unit_size = 1
            count = item.quantity // unit_size
        item.edit_unit_count = count
        item.edit_unit_rate = item.unit_rate if item.unit_rate > 0 else money(item.unit_price * unit_size)
    return render(request, "api/egg_pos_sale_edit.html", {
        "sale": sale,
        "products": EggPOSProduct.objects.filter(is_active=True).order_by("name"),
        "unit_choices": EggPOSSaleItem.SALE_UNIT_CHOICES,
    })


@login_required
@require_POST
def undo_pos_sale_reversal(request, sale_id):
    if not _invoice_admin(request):
        return _deny(request, "Only an administrator can restore invoices.")
    if not _verify_invoice_admin_password(request):
        return redirect("egg_pos_sale_detail", sale_id=sale_id)
    try:
        sale = restore_invoice(sale_id, request.user, (request.POST.get("reason") or "").strip())
        messages.success(request, f"{sale.sale_number} restored. Original FIFO lots, payments and ledger entries are active again.")
    except (ValueError, ArithmeticError) as error:
        messages.error(request, str(error))
    return redirect("egg_pos_sale_detail", sale_id=sale_id)


@login_required
@require_POST
@transaction.atomic
def record_sale_payment(request, sale_id):
    if not can_sell(request.user):
        return _deny(request)
    sale=get_object_or_404(EggPOSSale.objects.select_for_update().prefetch_related("payments"),pk=sale_id)
    if hasattr(sale, 'online_order'):
        messages.error(request, 'Online COD must be settled through Online Order Management, not the ordinary invoice payment form.')
        return redirect('raynoor_admin_order_detail', order_id=sale.online_order.id)
    if sale.is_reversed:
        messages.error(request, "A reversed invoice cannot receive payments.")
        return redirect("egg_pos_sale_detail", sale_id=sale.id)
    if not can_manage(request.user) and sale.created_by_id != request.user.id:
        return _deny(request,"You can only receive payment against your own sales.")
    try:
        balance=money(sale.balance_due)
        if balance <= ZERO:
            raise ValueError("This invoice is already paid in full.")
        amount=_parse_money(request.POST.get("amount"),"Payment amount")
        if amount > balance:
            raise ValueError(f"Payment cannot exceed balance due Rs {balance:,.2f}.")
        method=request.POST.get("payment_method") or "cash"
        if method not in {v for v,_ in EggPOSSalePayment.PAYMENT_METHOD_CHOICES}:
            raise ValueError("Select a valid payment method.")
        payment_date=_parse_date(request.POST.get("payment_date"),"Payment date")
        payment = EggPOSSalePayment.objects.create(sale=sale,payment_date=payment_date,amount=amount,payment_method=method,reference=(request.POST.get("reference") or "").strip(),notes=(request.POST.get("notes") or "").strip(),recorded_by=request.user)
        sync_sale_payment(payment)
        messages.success(request,f"Payment Rs {amount:,.2f} recorded for {sale.sale_number}.")
    except Exception as error:
        messages.error(request,str(error))
    return redirect("egg_pos_sale_detail",sale_id=sale.id)


@login_required
@require_POST
def reverse_pos_sale(request, sale_id):
    if not _invoice_admin(request):
        return _deny(request, "Only an administrator can reverse invoices.")
    if not _verify_invoice_admin_password(request):
        return redirect("egg_pos_sale_detail", sale_id=sale_id)
    try:
        sale = reverse_invoice(sale_id, request.user, (request.POST.get("reason") or "").strip())
        messages.success(request, f"{sale.sale_number} reversed. Original stock allocations were returned and accounting removed.")
    except (ValueError, ArithmeticError) as error:
        messages.error(request, str(error))
    return redirect("egg_pos_sale_detail", sale_id=sale_id)


@login_required
@require_http_methods(["GET", "HEAD", "POST"])
def sale_invoice(request, sale_id):
    from django.http import FileResponse, HttpResponseForbidden
    from django.utils.cache import add_never_cache_headers
    from io import BytesIO
    from api.services.invoice_sharing import invoice_data, render_invoice_pdf

    if not can_sell(request.user):
        return _deny(request)
    sale=get_object_or_404(EggPOSSale.objects.select_related("created_by", "customer", "online_order").prefetch_related("items__product","payments__recorded_by"),pk=sale_id)
    if not can_manage(request.user) and sale.created_by_id != request.user.id:
        return _deny(request,"You can only view invoices for your own sales.")
    from api.services.customer_invoice_link import enabled, issue, whatsapp_url
    from api.models.customer_invoice_link import CustomerInvoiceLink
    share = None if sale.is_reversed else invoice_data(sale)
    if request.method == "POST":
        action = request.POST.get("customer_link_action")
        if action == "revoke":
            CustomerInvoiceLink.objects.filter(sale=sale).delete()
            messages.success(request, "Customer invoice link revoked.")
            return redirect("egg_pos_sale_invoice", sale_id=sale.pk)
        if action != "share" or not enabled() or not share or not share["number"]:
            return HttpResponseForbidden("Customer invoice sharing is unavailable.")
        try:
            public_url, share = issue(sale.pk)
        except ValueError:
            return HttpResponseForbidden("Reversed invoices cannot be shared.")
        response = redirect(whatsapp_url(share, public_url))
        add_never_cache_headers(response)
        response["Referrer-Policy"] = "no-referrer"
        return response
    if share is not None:
        share["public_links_enabled"] = enabled()
    if request.GET.get("format") == "pdf":
        if share is None:
            response = HttpResponseForbidden("Reversed invoices cannot be shared.")
        else:
            response = FileResponse(BytesIO(render_invoice_pdf(share)), as_attachment=True, filename=share["filename"], content_type="application/pdf")
            response["X-Content-Type-Options"] = "nosniff"
    else:
        response = render(request,"api/egg_pos_sale_invoice.html",{"sale":sale,"can_manage_pos":can_manage(request.user),"invoice_share":share})
    add_never_cache_headers(response)
    # Staff invoice contains same-origin POST forms protected by Django CSRF.
    # Keep the Referer/Origin for those forms, but never send it cross-origin.
    response["Referrer-Policy"] = (
        "no-referrer" if request.GET.get("format") == "pdf" else "same-origin"
    )
    return response


@login_required
@require_http_methods(["GET", "POST"])
def staff_access(request):
    if not is_admin(request.user):
        return _deny(request, "Only Admin can manage Egg POS staff access.")

    if request.method == "POST":
        try:
            user = get_object_or_404(User, pk=request.POST.get("user"))
            access, _ = EggPOSUserAccess.objects.get_or_create(user=user)
            requested_active = request.POST.get("is_active") == "on"
            requested_sell = request.POST.get("can_sell") == "on"
            requested_manage = request.POST.get("can_manage") == "on"
            commission_percent = _parse_money(
                request.POST.get("commission_percent") or "0",
                "Commission %",
                allow_zero=True,
            )
            if commission_percent > Decimal("100.00"):
                raise ValueError("Commission % cannot exceed 100%.")

            # Selecting any permission means this user must have active
            # Egg POS access. To fully disable access, Admin simply clears
            # Active, Can Sell and Can Manage.
            access.can_sell = requested_sell
            access.can_manage = requested_manage
            access.is_active = requested_active or requested_sell or requested_manage
            access.commission_percent = commission_percent
            access.save()
            messages.success(request, f"Egg POS access updated for {user.username}.")
            return redirect("egg_pos_staff_access")
        except Exception as error:
            messages.error(request, str(error))

    users = User.objects.filter(is_active=True).order_by("username")
    access_map = {row.user_id: row for row in EggPOSUserAccess.objects.select_related("user")}
    rows = [{"user": user, "access": access_map.get(user.id)} for user in users]
    return render(request, "api/egg_pos_staff_access.html", {"rows": rows})


def _egg_pos_salespeople():
    return User.objects.filter(
        is_active=True,
        egg_pos_access__is_active=True,
        egg_pos_access__can_sell=True,
    ).select_related("egg_pos_access").order_by("username")




def _commission_summary(user, today=None):
    today = today or timezone.localdate()
    month_start = today.replace(day=1)
    earned = money(
        EggPOSCommissionPeriod.objects.filter(
            salesperson=user,
            period_end__gte=month_start,
            period_end__lte=today,
        ).aggregate(total=Sum("commission_amount"))["total"] or ZERO
    )
    account = commission_account_summary(user, today=today)
    return {
        "month_earned": earned,
        "month_received": account["month_received"],
        "balance_due": account["posted_due"],
        "advance_balance": account["advance_balance"],
        "total_earned": account["total_earned"],
        "total_paid": account["total_paid"],
    }


def _pending_handover_total(user):
    return money(
        EggPOSCashHandoverRequest.objects.filter(
            salesperson=user,
            status="pending",
        ).aggregate(total=Sum("amount"))["total"] or ZERO
    )


def _refresh_unpaid_commissions_for_date(user, activity_date):
    from api.services.egg_pos_payroll import commission_closed
    if commission_closed(user.pk):
        return 0, 0
    refreshed = 0
    locked = 0
    periods = EggPOSCommissionPeriod.objects.filter(
        salesperson=user,
        period_start__lte=activity_date,
        period_end__gte=activity_date,
    ).prefetch_related("payments")
    for commission in periods:
        if Decimal(commission.amount_paid) > ZERO:
            locked += 1
            continue
        snapshot = commission_preview(user, commission.period_start, commission.period_end)
        commission.sales_revenue = snapshot["sales_revenue"]
        commission.cogs = snapshot["cogs"]
        commission.selling_expenses = snapshot["selling_expenses"]
        commission.commissionable_profit = snapshot["commissionable_profit"]
        commission.commission_percent = snapshot["commission_percent"]
        commission.commission_amount = snapshot["commission_amount"]
        commission.save(update_fields=[
            "sales_revenue", "cogs", "selling_expenses", "commissionable_profit",
            "commission_percent", "commission_amount",
        ])
        sync_commission_period(commission)
        refreshed += 1
    return refreshed, locked

def _report_range(request):
    """Resolve common accounting periods while preserving custom date ranges."""
    today = timezone.localdate()
    period = (request.GET.get("period") or "").strip().lower()
    month_start = today.replace(day=1)

    if period == "today":
        return today, today
    if period == "this_month":
        return month_start, today
    if period == "last_month":
        last_month_end = month_start - timedelta(days=1)
        return last_month_end.replace(day=1), last_month_end

    try:
        start_date = _parse_date(request.GET.get("start"), "Start date", default=month_start)
        end_date = _parse_date(request.GET.get("end"), "End date", default=today)
    except ValueError:
        start_date, end_date = month_start, today
    if end_date < start_date:
        start_date, end_date = end_date, start_date
    return start_date, end_date


def _report_period_key(request, start_date, end_date):
    requested = (request.GET.get("period") or "").strip().lower()
    if requested in {"today", "this_month", "last_month"}:
        return requested
    if request.GET.get("start") or request.GET.get("end"):
        return "custom"

    today = timezone.localdate()
    if start_date == today and end_date == today:
        return "today"
    if start_date == today.replace(day=1) and end_date == today:
        return "this_month"
    return "custom"


def _supplier_payment_account_code(method):
    return "1010" if method in {"bank_transfer", "easypaisa", "jazzcash"} else "1000"


def _supplier_payment_funds_guard(method, amount, effective_date):
    """Main Cash and Bank/Digital must not go below zero for new payments.

    Use the payment date (not an unrelated current-day balance), and serialize
    supplier-payment postings with a row lock on the affected account.
    """
    code = _supplier_payment_account_code(method)
    ChartOfAccount.objects.select_for_update().get(code=code)
    available = money(normal_account_balance(code, as_of=effective_date))
    if available < amount:
        label = "Main Cash" if code == "1000" else "Bank / Digital"
        raise ValueError(
            f"Insufficient {label} on {effective_date:%d %b %Y}: "
            f"Rs {available:,.2f} available, Rs {amount:,.2f} requested. "
            "Record missing receipts/deposits first or select the actual payment method."
        )


def _supplier_invoice_rows(supplier):
    rows = []
    for p in supplier.egg_pos_purchases.filter(is_voided=False).prefetch_related("payments", "supplier_returns"):
        credits = sum((r.supplier_credit for r in p.supplier_returns.all()
                       if not r.is_voided and r.settlement == "credit_note"), ZERO)
        total = money(p.payable_total)
        paid = money(p.amount_paid)
        rows.append(dict(key=f"retail:{p.pk}", date=p.purchase_date,
                         label=f"PUR-{p.pk:05d}", kind="Retail POS", total=total,
                         paid=paid, credits=credits, due=max(ZERO, total-paid-credits)))
    for p in supplier.material_receipts.filter(reversed_at__isnull=True).select_related("material").prefetch_related("supplier_payments"):
        total = money(p.total_cost)
        paid = total if p.payment_method != "payable" else sum((x.amount for x in p.supplier_payments.all()), ZERO)
        rows.append(dict(key=f"material:{p.pk}", date=p.received_date,
                         label=f"MAT-{p.pk:06d} · {p.material.name}", kind="Material", total=total,
                         paid=paid, credits=ZERO, due=max(ZERO, total-paid)))
    return sorted(rows, key=lambda r: (r["date"], r["key"]), reverse=True)


@login_required
@require_http_methods(["GET", "POST"])
def supplier_detail(request, supplier_id):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can view supplier ledgers.")

    supplier = get_object_or_404(EggPOSSupplier, pk=supplier_id)
    ensure_default_accounts()

    if request.method == "POST":
        action = (request.POST.get("action") or "record_payment").strip()
        try:
            if action == "correct_payment_method":
                if not _invoice_admin(request):
                    raise ValueError("Only authenticated POS administrators may correct supplier payments.")
                if not _verify_invoice_admin_password(request):
                    return redirect("egg_pos_supplier_detail", supplier_id=supplier.id)
                reason = (request.POST.get("reason") or "").strip()
                if len(reason) < 12:
                    raise ValueError("Please enter a meaningful correction reason (at least 12 characters).")
                payment_id = _parse_positive_int(request.POST.get("payment_id"), "Payment identifier")
                new_method = (request.POST.get("new_method") or "").strip()
                valid_correction_methods = {"cash", "bank_transfer", "easypaisa", "jazzcash"}
                if new_method not in valid_correction_methods:
                    raise ValueError("Select a valid replacement payment method.")
                with transaction.atomic():
                    # One supplier lock serializes payment/correction operations.
                    EggPOSSupplier.objects.select_for_update().get(pk=supplier.id)
                    payment = get_object_or_404(
                        EggPOSSupplierPayment.objects.select_for_update(),
                        pk=payment_id, supplier_id=supplier.id,
                    )
                    old_method = payment.payment_method
                    if old_method == new_method:
                        raise ValueError("The selected payment method is already recorded.")
                    # Only when the correction changes the actual funding account
                    # do we need to test additional funds in that account.
                    if _supplier_payment_account_code(old_method) != _supplier_payment_account_code(new_method):
                        _supplier_payment_funds_guard(new_method, money(payment.amount), payment.payment_date)
                    payment.payment_method = new_method
                    payment.save(update_fields=["payment_method"])
                    sync_supplier_payment(payment)  # Resync the *same* journal source key.
                    EggPOSSupplierPaymentMethodAudit.objects.create(
                        payment=payment, old_method=old_method, new_method=new_method,
                        reason=reason[:500], corrected_by=request.user,
                    )
                messages.success(request, f"Corrected supplier payment #{payment.pk}: {old_method} → {new_method}. Supplier payable unchanged.")
                return redirect("egg_pos_supplier_detail", supplier_id=supplier.id)

            if action != "record_payment":
                raise ValueError("Unknown supplier payment action.")
            payment_date = _parse_date(request.POST.get("payment_date"), "Payment date")
            if payment_date > timezone.localdate():
                raise ValueError("Supplier payment date cannot be in the future.")
            amount = _parse_money(request.POST.get("amount"), "Payment amount")
            method = (request.POST.get("payment_method") or "").strip()
            valid_methods = {"cash", "bank_transfer", "easypaisa", "jazzcash"}
            if method not in valid_methods:
                raise ValueError("Select Cash, Bank Transfer, Easypaisa or JazzCash explicitly.")
            purchase = None
            purchase_id = (request.POST.get("purchase") or "").strip()
            material_purchase = None
            with transaction.atomic():
                EggPOSSupplier.objects.select_for_update().get(pk=supplier.id)
                if purchase_id:
                    key = purchase_id if ":" in purchase_id else f"retail:{purchase_id}"
                    row = next((r for r in _supplier_invoice_rows(supplier) if r["key"] == key), None)
                    if row is None or row["due"] <= ZERO:
                        raise ValueError("Select an outstanding invoice belonging to this supplier.")
                    if payment_date < row["date"]:
                        raise ValueError("Payment date cannot precede the selected invoice.")
                    if amount > row["due"]:
                        raise ValueError(f"Payment exceeds invoice outstanding Rs {row['due']:,.2f}.")
                    kind, pk = key.split(":", 1)
                    if kind == "material":
                        material_purchase = RetailInputLot.objects.get(pk=pk, supplier=supplier, payment_method="payable", reversed_at__isnull=True)
                    else:
                        purchase = EggPOSPurchase.objects.get(pk=pk, supplier=supplier, is_voided=False)
                balance = money(gl_supplier_balance(supplier))
                if balance <= ZERO:
                    raise ValueError("This supplier has no outstanding payable in the ledger.")
                if amount > balance:
                    raise ValueError(f"Payment cannot exceed supplier payable Rs {balance:,.2f}.")
                _supplier_payment_funds_guard(method, amount, payment_date)
                payment = EggPOSSupplierPayment.objects.create(
                    supplier=supplier,
                    purchase=purchase,
                    material_purchase=material_purchase,
                    payment_date=payment_date,
                    amount=amount,
                    payment_method=method,
                    reference=(request.POST.get("reference") or "").strip(),
                    notes=(request.POST.get("notes") or "").strip(),
                    recorded_by=request.user,
                )
                sync_supplier_payment(payment)
            messages.success(request, f"Payment Rs {amount:,.2f} recorded for {supplier.name}.")
            return redirect("egg_pos_supplier_detail", supplier_id=supplier.id)
        except Exception as error:
            messages.error(request, str(error))

    purchases = list(
        supplier.egg_pos_purchases.filter(is_voided=False).select_related("created_by")
        .prefetch_related("items__product", "payments")
        .order_by("-purchase_date", "-id")
    )
    payments = list(supplier.payments.select_related("purchase", "material_purchase", "recorded_by").order_by("-payment_date", "-id")[:100])
    corrections = list(
        EggPOSSupplierPaymentMethodAudit.objects.filter(payment__supplier=supplier)
        .select_related("payment", "corrected_by").order_by("-created_at", "-id")[:100]
    )
    ledger_lines = list(
        party_activity(
            party_type="supplier",
            party_id=supplier.id,
            account_codes=["2000"],
        )
    )
    running = ZERO
    ledger_rows = []
    for row in ledger_lines:
        running = money(running + Decimal(row.credit or 0) - Decimal(row.debit or 0))
        ledger_rows.append({"line": row, "balance": running})

    return render(request, "api/egg_pos_supplier_detail.html", {
        "supplier": supplier,
        "purchases": purchases,
        "payments": payments,
        "invoice_rows": _supplier_invoice_rows(supplier),
        "corrections": corrections,
        "can_correct_payments": _invoice_admin(request),
        "main_cash_available": money(normal_account_balance("1000")),
        "bank_available": money(normal_account_balance("1010")),
        "ledger_rows": reversed(ledger_rows),
        "balance": money(gl_supplier_balance(supplier)),
        "payment_methods": EggPOSSupplierPayment.PAYMENT_METHOD_CHOICES,
        "today": timezone.localdate(),
    })


@login_required
@require_http_methods(["GET", "POST"])
def expenses(request):
    if not can_sell(request.user):
        return _deny(request)

    manage = can_manage(request.user)
    salespeople = list(_egg_pos_salespeople()) if manage else [request.user]

    if request.method == "POST":
        try:
            if manage:
                used_by = get_object_or_404(User, pk=request.POST.get("used_by"), is_active=True)
                if not can_sell(used_by):
                    raise ValueError("Selected staff member does not have active Egg POS sales access.")
            else:
                used_by = request.user

            expense_type = (request.POST.get("expense_type") or "fuel").strip()
            if expense_type not in {value for value, _ in EggPOSExpense.EXPENSE_TYPE_CHOICES}:
                raise ValueError("Select a valid expense type.")
            payment_source = (request.POST.get("payment_source") or "sales_collection").strip()
            if payment_source not in {value for value, _ in EggPOSExpense.PAYMENT_SOURCE_CHOICES}:
                raise ValueError("Select a valid payment source.")

            expense_date = _parse_date(request.POST.get("expense_date"), "Expense date")
            expense_amount = _parse_money(request.POST.get("amount"), "Expense amount")
            if manage and payment_source == "sales_collection":
                cash_available = money(staff_cash_balance(used_by, as_of=expense_date))
                if expense_amount > cash_available:
                    raise ValueError(
                        f"{used_by.username} has only Rs {cash_available:,.2f} sales cash available on this date. "
                        "Use Paid Personally if the salesperson used their own money."
                    )

            status = "approved" if manage else "pending"
            expense = EggPOSExpense.objects.create(
                expense_date=expense_date,
                expense_type=expense_type,
                amount=expense_amount,
                used_by=used_by,
                payment_source=payment_source,
                affects_commission=request.POST.get("affects_commission", "on") == "on",
                reference=(request.POST.get("reference") or "").strip(),
                notes=(request.POST.get("notes") or "").strip(),
                status=status,
                entered_by=request.user,
                approved_by=request.user if manage else None,
                approved_at=timezone.now() if manage else None,
            )
            if manage:
                sync_expense(expense)
                refreshed, locked = (0, 0)
                if expense.affects_commission:
                    refreshed, locked = _refresh_unpaid_commissions_for_date(expense.used_by, expense.expense_date)
                suffix = f" Commission recalculated for {refreshed} unpaid posted period(s)." if refreshed else ""
                if locked:
                    suffix += f" {locked} paid/part-paid period(s) were left unchanged."
                messages.success(request, f"{expense.get_expense_type_display()} Rs {expense.amount:,.2f} approved and posted.{suffix}")
            else:
                messages.success(request, f"Expense Rs {expense.amount:,.2f} submitted for approval.")
            return redirect("egg_pos_expenses")
        except Exception as error:
            messages.error(request, str(error))

    qs = EggPOSExpense.objects.select_related("used_by", "entered_by", "approved_by")
    if not manage:
        qs = qs.filter(used_by=request.user)
    rows = list(qs.order_by("-expense_date", "-id")[:200])
    pending_total = money(sum((Decimal(row.amount or 0) for row in rows if row.status == "pending"), ZERO))
    approved_total = money(sum((Decimal(row.amount or 0) for row in rows if row.status == "approved"), ZERO))

    return render(request, "api/egg_pos_expenses.html", {
        "expenses": rows,
        "salespeople": salespeople,
        "expense_types": EggPOSExpense.EXPENSE_TYPE_CHOICES,
        "payment_sources": EggPOSExpense.PAYMENT_SOURCE_CHOICES,
        "today": timezone.localdate(),
        "can_manage_pos": manage,
        "pending_total": pending_total,
        "approved_total": approved_total,
        "cash_to_hand_over": money(staff_cash_balance(request.user)) if not manage else ZERO,
    })


@login_required
@require_POST
def approve_expense(request, expense_id):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can approve expenses.")
    expense = get_object_or_404(EggPOSExpense.objects.select_related("used_by", "entered_by"), pk=expense_id)
    try:
        if expense.status != "pending":
            raise ValueError("Only pending expenses can be approved or rejected.")
        action = (request.POST.get("action") or "approve").strip().lower()
        posted_source = (request.POST.get("payment_source") or "").strip()
        if posted_source:
            valid_sources = {value for value, _ in EggPOSExpense.PAYMENT_SOURCE_CHOICES}
            if posted_source not in valid_sources:
                raise ValueError("Select a valid payment source.")
            expense.payment_source = posted_source
        if action == "approve":
            if expense.payment_source == "sales_collection":
                cash_available = money(staff_cash_balance(expense.used_by, as_of=expense.expense_date))
                if Decimal(expense.amount or 0) > cash_available:
                    raise ValueError(
                        f"{expense.used_by.username} has only Rs {cash_available:,.2f} sales cash available on this date. "
                        "Change the payment source to personal/company payment before approval."
                    )
            with transaction.atomic():
                expense.status = "approved"
                expense.approved_by = request.user
                expense.approved_at = timezone.now()
                expense.rejection_reason = ""
                expense.save(update_fields=["status", "approved_by", "approved_at", "rejection_reason", "payment_source", "updated_at"])
                sync_expense(expense)
                refreshed, locked = (0, 0)
                if expense.affects_commission:
                    refreshed, locked = _refresh_unpaid_commissions_for_date(expense.used_by, expense.expense_date)
            suffix = f" Commission recalculated for {refreshed} unpaid posted period(s)." if refreshed else ""
            if locked:
                suffix += f" {locked} paid/part-paid period(s) were not changed and may need an adjustment."
            messages.success(request, f"Expense Rs {expense.amount:,.2f} approved. It now reduces {expense.used_by.username}'s cash/commission as applicable.{suffix}")
        elif action == "reject":
            expense.status = "rejected"
            expense.approved_by = request.user
            expense.approved_at = timezone.now()
            expense.rejection_reason = (request.POST.get("rejection_reason") or "").strip()
            expense.save(update_fields=["status", "approved_by", "approved_at", "rejection_reason", "updated_at"])
            messages.success(request, "Expense rejected; no accounting entry was posted.")
        else:
            raise ValueError("Invalid approval action.")
    except Exception as error:
        messages.error(request, str(error))
    return redirect("egg_pos_expenses")


@login_required
@require_http_methods(["GET", "POST"])
def cash_settlements(request):
    if not can_sell(request.user):
        return _deny(request)

    manage = can_manage(request.user)
    today = timezone.localdate()
    start_date, end_date = _report_range(request)
    period_key = _report_period_key(request, start_date, end_date)
    salespeople = list(_egg_pos_salespeople()) if manage else [request.user]

    if request.method == "POST":
        action = (request.POST.get("action") or "").strip().lower()
        try:
            if action == "submit_handover":
                if manage:
                    raise ValueError("Management can record cash directly; salesperson submissions are for sales staff.")
                handover_date = _parse_date(request.POST.get("handover_date"), "Handover date", default=today)
                current = money(staff_cash_balance(request.user, as_of=handover_date))
                pending = _pending_handover_total(request.user)
                available_to_submit = money(max(Decimal(current) - Decimal(pending), ZERO))
                if available_to_submit <= ZERO:
                    raise ValueError("You have no additional cash available to submit. Wait for pending handovers to be confirmed.")
                amount = _parse_money(request.POST.get("amount"), "Handover amount")
                if amount > available_to_submit:
                    raise ValueError(
                        f"You can submit up to Rs {available_to_submit:,.2f}. "
                        f"Rs {pending:,.2f} is already awaiting confirmation."
                    )
                destination = (request.POST.get("destination") or "cash").strip()
                if destination not in {value for value, _ in EggPOSCashSettlement.DESTINATION_CHOICES}:
                    raise ValueError("Select Cash Handover or Bank Transfer.")
                handover = EggPOSCashHandoverRequest.objects.create(
                    salesperson=request.user,
                    handover_date=handover_date,
                    amount=amount,
                    destination=destination,
                    reference=(request.POST.get("reference") or "").strip(),
                    notes=(request.POST.get("notes") or "").strip(),
                )
                messages.success(
                    request,
                    f"Rs {handover.amount:,.2f} submitted for confirmation. Your official cash balance changes only after management confirms receipt.",
                )
                return redirect("egg_pos_cash_settlements")

            if not manage:
                raise ValueError("Only Egg POS management can confirm or reject cash handovers.")

            if action == "approve_handover":
                handover = get_object_or_404(
                    EggPOSCashHandoverRequest.objects.select_related("salesperson"),
                    pk=request.POST.get("handover_id"),
                )
                if handover.status != "pending":
                    raise ValueError("This handover has already been reviewed.")
                current = money(staff_cash_balance(handover.salesperson, as_of=handover.handover_date))
                if current <= ZERO or Decimal(handover.amount) > Decimal(current):
                    raise ValueError(
                        f"{handover.salesperson.username}'s available sales cash on {handover.handover_date} is Rs {current:,.2f}. "
                        "Review their cash ledger before confirming."
                    )
                with transaction.atomic():
                    settlement = EggPOSCashSettlement.objects.create(
                        salesperson=handover.salesperson,
                        settlement_date=handover.handover_date,
                        amount=handover.amount,
                        destination=handover.destination,
                        reference=handover.reference,
                        notes=handover.notes,
                        recorded_by=request.user,
                    )
                    sync_cash_settlement(settlement)
                    handover.status = "confirmed"
                    handover.reviewed_by = request.user
                    handover.reviewed_at = timezone.now()
                    handover.rejection_reason = ""
                    handover.settlement = settlement
                    handover.save(update_fields=["status", "reviewed_by", "reviewed_at", "rejection_reason", "settlement"])
                messages.success(
                    request,
                    f"Rs {handover.amount:,.2f} confirmed from {handover.salesperson.username}. Their cash-to-hand-over balance was reduced.",
                )
                return redirect(f"{request.path}?staff={handover.salesperson_id}")

            if action == "reject_handover":
                handover = get_object_or_404(
                    EggPOSCashHandoverRequest.objects.select_related("salesperson"),
                    pk=request.POST.get("handover_id"),
                )
                if handover.status != "pending":
                    raise ValueError("This handover has already been reviewed.")
                handover.status = "rejected"
                handover.reviewed_by = request.user
                handover.reviewed_at = timezone.now()
                handover.rejection_reason = (request.POST.get("rejection_reason") or "").strip()
                handover.save(update_fields=["status", "reviewed_by", "reviewed_at", "rejection_reason"])
                messages.success(request, f"Handover submission from {handover.salesperson.username} rejected.")
                return redirect(f"{request.path}?staff={handover.salesperson_id}")

            if action in {"receive_direct", ""}:
                salesperson = get_object_or_404(User, pk=request.POST.get("salesperson"), is_active=True)
                if not can_sell(salesperson):
                    raise ValueError("Selected staff member does not have active Egg POS sales access.")
                settlement_date = _parse_date(request.POST.get("settlement_date"), "Settlement date")
                current = money(staff_cash_balance(salesperson, as_of=settlement_date))
                if current <= ZERO:
                    raise ValueError(f"{salesperson.username} has no positive sales cash to hand over on {settlement_date}.")
                amount = _parse_money(request.POST.get("amount"), "Settlement amount")
                if amount > current:
                    raise ValueError(f"Settlement cannot exceed cash held Rs {current:,.2f} on {settlement_date}.")
                destination = (request.POST.get("destination") or "cash").strip()
                if destination not in {value for value, _ in EggPOSCashSettlement.DESTINATION_CHOICES}:
                    raise ValueError("Select a valid settlement destination.")
                settlement = EggPOSCashSettlement.objects.create(
                    salesperson=salesperson,
                    settlement_date=settlement_date,
                    amount=amount,
                    destination=destination,
                    reference=(request.POST.get("reference") or "").strip(),
                    notes=(request.POST.get("notes") or "").strip(),
                    recorded_by=request.user,
                )
                sync_cash_settlement(settlement)
                messages.success(request, f"Rs {amount:,.2f} received from {salesperson.username}. Their cash-to-hand-over balance was reduced.")
                return redirect(f"{request.path}?staff={salesperson.id}")

            raise ValueError("Invalid cash handover action.")
        except Exception as error:
            messages.error(request, str(error))

    # Management sees everyone; sales staff see only themselves.
    staff_rows = []
    for user in salespeople:
        current_balance = money(staff_cash_balance(user))
        pending_handover = _pending_handover_total(user)
        cash_to_submit = money(max(Decimal(current_balance) - Decimal(pending_handover), ZERO))
        period_lines = JournalLine.objects.filter(
            account__code="1040",
            entry__module="egg_pos",
            party_type="user",
            party_id=user.id,
            entry__entry_date__gte=start_date,
            entry__entry_date__lte=end_date,
        )
        period_totals = period_lines.aggregate(debit=Sum("debit"), credit=Sum("credit"))
        collected = money(period_totals["debit"] or ZERO)
        cleared = money(period_totals["credit"] or ZERO)
        approved_deductions = money(
            EggPOSExpense.objects.filter(
                used_by=user,
                status="approved",
                payment_source="sales_collection",
                expense_date__gte=start_date,
                expense_date__lte=end_date,
            ).aggregate(total=Sum("amount"))["total"] or ZERO
        )
        handovers = money(
            EggPOSCashSettlement.objects.filter(
                salesperson=user,
                settlement_date__gte=start_date,
                settlement_date__lte=end_date,
            ).aggregate(total=Sum("amount"))["total"] or ZERO
        )
        pending_expenses = money(
            EggPOSExpense.objects.filter(used_by=user, status="pending").aggregate(total=Sum("amount"))["total"] or ZERO
        )
        staff_rows.append({
            "user": user,
            "cash_balance": current_balance,
            "pending_handover": pending_handover,
            "cash_to_submit": cash_to_submit,
            "period_collected": collected,
            "period_cleared": cleared,
            "approved_deductions": approved_deductions,
            "handovers": handovers,
            "pending_expenses": pending_expenses,
            "reimbursement": money(staff_reimbursement_balance(user)),
            "commission_payable": money(staff_commission_balance(user)),
        })

    selected = None
    if salespeople:
        if manage and request.GET.get("staff"):
            try:
                selected_id = int(request.GET.get("staff"))
                selected = next((u for u in salespeople if u.id == selected_id), None)
            except (TypeError, ValueError):
                selected = None
        selected = selected or (request.user if not manage else salespeople[0])

    ledger_rows = []
    opening_balance = ZERO
    closing_balance = ZERO
    selected_summary = None
    if selected:
        selected_summary = next((row for row in staff_rows if row["user"].id == selected.id), None)
        opening_totals = JournalLine.objects.filter(
            account__code="1040",
            entry__module="egg_pos",
            party_type="user",
            party_id=selected.id,
            entry__entry_date__lt=start_date,
        ).aggregate(debit=Sum("debit"), credit=Sum("credit"))
        opening_balance = money(Decimal(opening_totals["debit"] or 0) - Decimal(opening_totals["credit"] or 0))
        running = opening_balance
        activity = JournalLine.objects.filter(
            account__code="1040",
            entry__module="egg_pos",
            party_type="user",
            party_id=selected.id,
            entry__entry_date__gte=start_date,
            entry__entry_date__lte=end_date,
        ).select_related("entry", "account").order_by("entry__entry_date", "entry_id", "id")
        for journal_line in activity:
            running = money(running + Decimal(journal_line.debit or 0) - Decimal(journal_line.credit or 0))
            ledger_rows.append({"line": journal_line, "balance": running})
        closing_balance = running

    settlements = EggPOSCashSettlement.objects.select_related("salesperson", "recorded_by")
    requests_qs = EggPOSCashHandoverRequest.objects.select_related("salesperson", "reviewed_by", "settlement")
    if not manage:
        settlements = settlements.filter(salesperson=request.user)
        requests_qs = requests_qs.filter(salesperson=request.user)
    elif selected:
        settlements = settlements.filter(salesperson=selected)
        requests_qs = requests_qs.filter(salesperson=selected)
    settlements = settlements.order_by("-settlement_date", "-id")[:100]
    pending_requests = (
        EggPOSCashHandoverRequest.objects.filter(status="pending").select_related("salesperson").order_by("handover_date", "id")
        if manage else requests_qs.filter(status="pending").order_by("handover_date", "id")
    )
    handover_requests = requests_qs.order_by("-handover_date", "-id")[:100]

    return render(request, "api/egg_pos_cash_settlements.html", {
        "staff_rows": staff_rows,
        "selected": selected,
        "selected_summary": selected_summary,
        "ledger_rows": list(reversed(ledger_rows)),
        "opening_balance": opening_balance,
        "closing_balance": closing_balance,
        "settlements": settlements,
        "handover_requests": handover_requests,
        "pending_requests": pending_requests,
        "destinations": EggPOSCashSettlement.DESTINATION_CHOICES,
        "today": today,
        "start_date": start_date,
        "end_date": end_date,
        "period_key": period_key,
        "can_manage_pos": manage,
    })


@login_required
@require_http_methods(["GET", "POST"])
def commissions(request):
    if not can_sell(request.user):
        return _deny(request)

    manage = can_manage(request.user)
    salespeople = list(_egg_pos_salespeople()) if manage else [request.user]
    today = timezone.localdate()
    week_start = today - timedelta(days=today.weekday())
    requested_period = (request.GET.get("period") or "").strip().lower()

    selected_id = request.GET.get("salesperson") or request.POST.get("salesperson")
    selected = request.user
    if manage and salespeople:
        selected = salespeople[0]
        if selected_id:
            selected = get_object_or_404(User, pk=selected_id, is_active=True)

    if request.GET.get("start") or request.GET.get("end"):
        period_key = "custom"
        start_date = _parse_date(request.GET.get("start"), "Period start", default=week_start)
        end_date = _parse_date(request.GET.get("end"), "Period end", default=today)
    elif requested_period == "last_week":
        period_key = "last_week"
        end_date = week_start - timedelta(days=1)
        start_date = end_date - timedelta(days=6)
    elif requested_period == "this_month":
        period_key = "this_month"
        start_date = today.replace(day=1)
        end_date = today
    else:
        period_key = "this_week"
        start_date = week_start
        end_date = today

    # POST uses the explicit hidden dates from the form.
    if request.method == "POST":
        posted_start = request.POST.get("period_start")
        posted_end = request.POST.get("period_end")
        if posted_start:
            start_date = _parse_date(posted_start, "Period start", default=start_date)
        if posted_end:
            end_date = _parse_date(posted_end, "Period end", default=end_date)
    if end_date < start_date:
        start_date, end_date = end_date, start_date

    if request.method == "POST":
        action = (request.POST.get("action") or "post").strip()
        try:
            if not manage:
                raise ValueError("Only Egg POS management can post or pay commissions.")
            if action == "post":
                salesperson = get_object_or_404(User, pk=request.POST.get("salesperson"), is_active=True)
                period_start = _parse_date(request.POST.get("period_start"), "Period start")
                period_end = _parse_date(request.POST.get("period_end"), "Period end")
                if period_end < period_start:
                    raise ValueError("Period end cannot be before period start.")
                if period_end > today:
                    raise ValueError("Cannot finalize commission for future dates.")
                from api.services.egg_pos_payroll import salary_cutoff
                salary_from = salary_cutoff(salesperson.pk)
                if salary_from is not None and period_end >= salary_from:
                    raise ValueError(
                        f"Salary starts {salary_from:%d %b %Y} for this employee. "
                        "Do not post overlapping commission. Historical commission remains payable."
                    )
                # Serialize postings for a salesperson so two requests cannot
                # skip or overlap dates under concurrent administrators.
                with transaction.atomic():
                    User.objects.select_for_update().get(pk=salesperson.pk)
                    from api.services.egg_pos_payroll import commission_closed
                    if commission_closed(salesperson.pk):
                        raise ValueError("Commission is closed for this employee; use Salary Payroll.")
                    latest = (EggPOSCommissionPeriod.objects.filter(salesperson=salesperson)
                              .order_by("-period_end", "-pk").first())
                    required_start = next_commission_start(latest)
                    if required_start and period_start != required_start:
                        raise ValueError(
                            f"Commission must start on {required_start:%d %b %Y}, the day after "
                            "the last finalized period. Include every unposted day, even a loss-making day."
                        )
                    overlap = EggPOSCommissionPeriod.objects.filter(
                        salesperson=salesperson,
                        period_start__lte=period_end,
                        period_end__gte=period_start,
                    ).exists()
                    if overlap:
                        raise ValueError("This salesperson already has a posted period overlapping these dates.")
                    pending_expenses = EggPOSExpense.objects.filter(
                        used_by=salesperson, status="pending", affects_commission=True,
                        expense_date__gte=period_start, expense_date__lte=period_end,
                    ).count()
                    if pending_expenses:
                        raise ValueError(
                            f"There are {pending_expenses} pending commission-affecting expense(s). "
                            "Approve or reject them before posting."
                        )
                    snapshot = commission_preview(salesperson, period_start, period_end)
                    if snapshot["commission_percent"] <= ZERO:
                        raise ValueError("Set this salesperson's Commission % in Staff Access first.")
                    carried_in = latest.loss_carry_out if latest else ZERO
                    result = commission_with_loss(snapshot, carried_in)
                    # Closing a no-commission/negative period is essential:
                    # it records the loss and makes the next day postable.
                    commission = EggPOSCommissionPeriod.objects.create(
                        salesperson=salesperson,
                        period_start=period_start, period_end=period_end,
                        sales_revenue=snapshot["sales_revenue"],
                        cogs=snapshot["cogs"],
                        selling_expenses=snapshot["selling_expenses"],
                        commissionable_profit=result["net_profit"],
                        commission_percent=snapshot["commission_percent"],
                        commission_amount=result["commission_amount"],
                        loss_carry_in=result["loss_in"],
                        loss_carry_out=result["loss_out"],
                        notes=(request.POST.get("notes") or "").strip(),
                        posted_by=request.user,
                    )
                    sync_commission_period(commission)
                    adjusted = apply_commission_advances(salesperson.id)
                messages.success(
                    request,
                    f"Finalized {period_start:%d %b}–{period_end:%d %b %Y}. "
                    f"Commission: Rs {commission.commission_amount:,.2f}; "
                    f"loss carried forward: Rs {commission.loss_carry_out:,.2f}; "
                    f"advance applied: Rs {adjusted:,.2f}."
                )
                return redirect(f"{request.path}?salesperson={salesperson.id}&period=this_month")
            elif action == "record_payment":
                salesperson = get_object_or_404(User, pk=request.POST.get("salesperson"), is_active=True)
                if not can_sell(salesperson):
                    raise ValueError("Choose a salesperson with active Egg POS sales access.")
                password = request.POST.get("admin_password") or ""
                if not request.user.has_usable_password() or not request.user.check_password(password):
                    raise ValueError("Your admin password is required to record a commission payment or advance.")
                paid_on = _parse_date(request.POST.get("payment_date"), "Payment date", default=today)
                if paid_on > today:
                    raise ValueError("Payment date cannot be in the future.")
                from api.services.egg_pos_payroll import salary_cutoff
                if salary_cutoff(salesperson.pk) is not None:
                    from api.models.egg_pos import EggPOSCommissionPeriod as _SalarySwitchCommissionPeriod
                    remaining_commission = sum(
                        (p.balance_due for p in _SalarySwitchCommissionPeriod.objects.filter(salesperson=salesperson)),
                        Decimal('0.00'),
                    )
                    amount_to_pay = _parse_money(request.POST.get("amount"), "Commission payment")
                    if amount_to_pay > remaining_commission:
                        raise ValueError(
                            f"This employee has switched to salary. Only Rs {remaining_commission:,.2f} "
                            "historical commission is payable; new commission advances are disabled."
                        )
                payment, applied, repeated = record_commission_cash_payment(
                    salesperson_id=salesperson.pk,
                    amount=_parse_money(request.POST.get("amount"), "Commission payment"),
                    payment_date=paid_on,
                    payment_method=(request.POST.get("payment_method") or "bank_transfer").strip(),
                    reference=request.POST.get("reference", ""), notes=request.POST.get("notes", ""),
                    recorded_by=request.user, request_token=request.POST.get("request_token"),
                )
                remaining = money(payment.advance_remaining)
                if repeated:
                    messages.info(request, "This payment request was already saved; no second cash movement was recorded.")
                else:
                    messages.success(request, f"Recorded Rs {payment.amount:,.2f}. Applied to posted commissions: Rs {applied:,.2f}; advance remaining: Rs {remaining:,.2f}.")
                return redirect(f"{request.path}?salesperson={salesperson.id}&period=this_month")
            elif action == "recalculate":
                with transaction.atomic():
                    commission = get_object_or_404(
                        EggPOSCommissionPeriod.objects.select_related("salesperson").prefetch_related(
                            "payments", "advance_allocations"
                        ), pk=request.POST.get("commission_id"),
                    )
                    User.objects.select_for_update().get(pk=commission.salesperson_id)
                    from api.services.egg_pos_payroll import commission_closed
                    if commission_closed(commission.salesperson_id):
                        raise ValueError("Commission history is closed for this employee.")
                    if Decimal(commission.amount_paid) > ZERO:
                        raise ValueError("A paid or partially paid period cannot be recalculated. Use an audited adjustment.")
                    if EggPOSCommissionPeriod.objects.filter(
                        salesperson_id=commission.salesperson_id,
                        period_end__gt=commission.period_end,
                    ).exists():
                        raise ValueError(
                            "Cannot recalculate an earlier finalized period because later loss balances "
                            "depend on it. Use an audited adjustment instead."
                        )
                    if EggPOSExpense.objects.filter(
                        used_by_id=commission.salesperson_id, status="pending", affects_commission=True,
                        expense_date__gte=commission.period_start,
                        expense_date__lte=commission.period_end,
                    ).exists():
                        raise ValueError("Resolve pending commission-affecting expenses before recalculating.")
                    snapshot = commission_preview(
                        commission.salesperson, commission.period_start, commission.period_end
                    )
                    result = commission_with_loss(snapshot, commission.loss_carry_in)
                    commission.sales_revenue = snapshot["sales_revenue"]
                    commission.cogs = snapshot["cogs"]
                    commission.selling_expenses = snapshot["selling_expenses"]
                    commission.commissionable_profit = result["net_profit"]
                    commission.commission_percent = snapshot["commission_percent"]
                    commission.commission_amount = result["commission_amount"]
                    commission.loss_carry_out = result["loss_out"]
                    commission.save(update_fields=[
                        "sales_revenue", "cogs", "selling_expenses", "commissionable_profit",
                        "commission_percent", "commission_amount", "loss_carry_out",
                    ])
                    sync_commission_period(commission)
                messages.success(
                    request,
                    f"Latest commission period recalculated. Earned: Rs {commission.commission_amount:,.2f}; "
                    f"loss carried: Rs {commission.loss_carry_out:,.2f}."
                )
                return redirect(
                    f"{request.path}?salesperson={commission.salesperson_id}"
                    f"&start={commission.period_start}&end={commission.period_end}"
                )
            elif action == "pay":
                commission = get_object_or_404(EggPOSCommissionPeriod.objects.prefetch_related("payments"), pk=request.POST.get("commission_id"))
                balance = money(commission.balance_due)
                amount = _parse_money(request.POST.get("amount"), "Payment amount")
                if amount > balance:
                    raise ValueError(f"Payment cannot exceed commission balance Rs {balance:,.2f}.")
                method = (request.POST.get("payment_method") or "bank_transfer").strip()
                if method not in {value for value, _ in EggPOSCommissionPayment.PAYMENT_METHOD_CHOICES}:
                    raise ValueError("Select a valid payment method.")
                payment = EggPOSCommissionPayment.objects.create(
                    commission=commission,
                    payment_date=_parse_date(request.POST.get("payment_date"), "Payment date"),
                    amount=amount,
                    payment_method=method,
                    reference=(request.POST.get("reference") or "").strip(),
                    notes=(request.POST.get("notes") or "").strip(),
                    recorded_by=request.user,
                )
                sync_commission_payment(payment)
                messages.success(request, f"Commission payment Rs {amount:,.2f} recorded for {commission.salesperson.username}.")
                return redirect(f"{request.path}?salesperson={commission.salesperson_id}&period=this_week")
            else:
                raise ValueError("Invalid commission action.")
        except Exception as error:
            messages.error(request, str(error))

    preview = commission_preview(selected, start_date, end_date) if selected else None
    commission_summary = _commission_summary(selected, today) if selected else {"month_earned": ZERO, "month_received": ZERO, "balance_due": ZERO}
    month_start = today.replace(day=1)
    pending_expenses_count = 0
    overlap_periods = []
    if selected:
        pending_expenses_count = EggPOSExpense.objects.filter(
            used_by=selected,
            status="pending",
            affects_commission=True,
            expense_date__gte=start_date,
            expense_date__lte=end_date,
        ).count()
        overlap_periods = list(EggPOSCommissionPeriod.objects.filter(
            salesperson=selected,
            period_start__lte=end_date,
            period_end__gte=start_date,
        ).prefetch_related("payments").order_by("period_start"))

    periods = EggPOSCommissionPeriod.objects.select_related("salesperson", "posted_by").prefetch_related("payments")
    if selected:
        periods = periods.filter(salesperson=selected)
    elif not manage:
        periods = periods.filter(salesperson=request.user)
    periods = periods.order_by("-period_end", "-id")[:100]

    commission_account = commission_account_summary(selected, today=today) if selected else None
    advance_payments = (
        EggPOSCommissionAdvancePayment.objects.filter(salesperson=selected)
        .select_related("recorded_by").prefetch_related("allocations__commission")
        .order_by("-payment_date", "-pk")[:30]
        if selected else []
    )
    # Full-range sales/profit are read-only. Only the next chronological
    # unposted period can be finalized. Do not display cherry-picked profitable
    # days as payable if an earlier unposted day is excluded from the filter.
    latest_posted = (
        EggPOSCommissionPeriod.objects.filter(salesperson=selected)
        .order_by("-period_end", "-pk").first()
        if selected else None
    )
    required_start = next_commission_start(latest_posted)
    current_loss = money(latest_posted.loss_carry_out if latest_posted else ZERO)
    from api.services.egg_pos_payroll import commission_closed
    closed_commission = bool(selected and commission_closed(selected.pk))
    open_dates = unposted_date_ranges(start_date, end_date, overlap_periods) if selected and not closed_commission else []
    unposted_rows = []
    unposted_earned = ZERO
    unposted_sales = ZERO
    unposted_cogs = ZERO
    unposted_expenses = ZERO
    unposted_net = ZERO
    for from_date, to_date in open_dates:
        estimate = commission_preview(selected, from_date, to_date)
        # If a later selected start skips any unposted dates, don't assign a
        # payout estimate that ignores the unseen expense/loss history.
        eligible = (not required_start or from_date == required_start) and to_date <= today
        result = commission_with_loss(estimate, current_loss) if eligible else None
        pending = EggPOSExpense.objects.filter(
            used_by=selected, status="pending", affects_commission=True,
            expense_date__gte=from_date, expense_date__lte=to_date,
        ).count()
        unposted_rows.append({
            "start": from_date, "end": to_date,
            "estimate": estimate, "pending_expenses": pending,
            "eligible": eligible, "result": result,
        })
        if eligible:
            current_loss = result["loss_out"]
            required_start = to_date + timedelta(days=1)
            unposted_earned += result["commission_amount"]
        unposted_sales += estimate["sales_revenue"]
        unposted_cogs += estimate["cogs"]
        unposted_expenses += estimate["selling_expenses"]
        unposted_net += estimate["net_after_expenses"]

    overlap_earned = money(sum((p.commission_amount for p in overlap_periods), ZERO))
    overlap_paid = money(sum((p.amount_paid for p in overlap_periods), ZERO))
    overlap_due = money(sum((p.balance_due for p in overlap_periods), ZERO))
    estimated_unposted = money(unposted_earned)
    boundary_periods = any(
        p.period_start < start_date or p.period_end > end_date
        for p in overlap_periods
    )
    # This value is informational only. It is NOT a payable liability until
    # commission for those unposted dates has been finalized and posted.
    estimated_total_due = money((commission_account["posted_due"] if commission_account else ZERO) + estimated_unposted)
    report = {
        "posted_earned": overlap_earned,
        "posted_paid": overlap_paid,
        "posted_due": overlap_due,
        "unposted_estimate": estimated_unposted,
        "unposted_sales": money(unposted_sales),
        "unposted_cogs": money(unposted_cogs),
        "unposted_expenses": money(unposted_expenses),
        "unposted_net": money(unposted_net),
        "has_boundary_periods": boundary_periods,
        "unposted_rows": unposted_rows,
        "next_start": next_commission_start(latest_posted),
        "loss_brought_forward": money(latest_posted.loss_carry_out if latest_posted else ZERO),
        "has_skipped_dates": any(not r["eligible"] for r in unposted_rows),
        "can_post_selected": bool(selected and len(unposted_rows) == 1 and unposted_rows[0]["eligible"]),
    }
    return render(request, "api/egg_pos_commissions.html", {
        "commission_account": commission_account,
        "commission_closed": closed_commission,
        "advance_payments": advance_payments,
        "payment_token": str(uuid4()),
        "overlap_paid": overlap_paid,
        "estimated_unposted": estimated_unposted,
        "estimated_total_due": estimated_total_due,
        "commission_period_report": report,
        "salespeople": salespeople,
        "selected": selected,
        "start_date": start_date,
        "end_date": end_date,
        "period_key": period_key,
        "preview": preview,
        "periods": periods,
        "overlap_periods": overlap_periods,
        "pending_expenses_count": pending_expenses_count,
        "commission_summary": commission_summary,
        "month_start": month_start,
        "payment_methods": EggPOSCommissionPayment.PAYMENT_METHOD_CHOICES,
        "today": today,
        "can_manage_pos": manage,
    })


@login_required
def owner_capital(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can manage owner capital.")
    ensure_default_accounts()

    if request.method == "POST":
        try:
            action = (request.POST.get("action") or "add").strip().lower()
            if action == "delete":
                capital = get_object_or_404(EggPOSOwnerCapitalTransaction, pk=request.POST.get("capital_id"))
                if capital.transaction_type == "owner_loan":
                    current_loan_balance = money(normal_account_balance("2040"))
                    if current_loan_balance - money(capital.amount) < ZERO:
                        raise ValueError("This owner loan cannot be removed because repayments already depend on it. Reverse or correct the repayment first.")
                with transaction.atomic():
                    JournalEntry.objects.filter(source_key=f"egg_pos:owner_capital:{capital.id}").delete()
                    label = capital.get_transaction_type_display()
                    amount = money(capital.amount)
                    capital.delete()
                messages.success(request, f"{label} Rs {amount:,.2f} removed and the books were updated.")
                return redirect("egg_pos_owner_capital")

            transaction_type = (request.POST.get("transaction_type") or "opening").strip()
            valid_types = {choice[0] for choice in EggPOSOwnerCapitalTransaction.TRANSACTION_TYPE_CHOICES}
            if transaction_type not in valid_types:
                raise ValueError("Choose a valid capital transaction type.")
            if transaction_type == "opening" and EggPOSOwnerCapitalTransaction.objects.filter(transaction_type="opening").exists():
                raise ValueError("Opening owner capital is already recorded. Use Additional Owner Investment, or delete/correct the opening entry first.")
            cash_account = (request.POST.get("cash_account") or "cash").strip()
            valid_accounts = {choice[0] for choice in EggPOSOwnerCapitalTransaction.CASH_ACCOUNT_CHOICES}
            if cash_account not in valid_accounts:
                raise ValueError("Choose Main Cash or Bank / Digital.")
            capital_date = _parse_date(request.POST.get("transaction_date"), "Transaction date")
            amount = _parse_money(request.POST.get("amount"), "Amount")
            if transaction_type == "loan_repayment":
                loan_balance_at_date = money(normal_account_balance("2040", as_of=capital_date))
                if amount > loan_balance_at_date:
                    raise ValueError(f"Loan repayment cannot exceed the owner loan balance of Rs {loan_balance_at_date:,.2f} on {capital_date:%d %b %Y}.")
            with transaction.atomic():
                capital = EggPOSOwnerCapitalTransaction.objects.create(
                    transaction_date=capital_date,
                    transaction_type=transaction_type,
                    amount=amount,
                    cash_account=cash_account,
                    reference=(request.POST.get("reference") or "").strip(),
                    notes=(request.POST.get("notes") or "").strip(),
                    recorded_by=request.user,
                )
                sync_owner_capital(capital)
            messages.success(request, f"{capital.get_transaction_type_display()} Rs {amount:,.2f} recorded.")
            return redirect("egg_pos_owner_capital")
        except Exception as error:
            messages.error(request, str(error))

    as_of = timezone.localdate()
    transactions = EggPOSOwnerCapitalTransaction.objects.select_related("recorded_by").all()
    suggested_date = as_of
    if not transactions.exists():
        suggested_date = JournalEntry.objects.filter(module="egg_pos").order_by("entry_date").values_list("entry_date", flat=True).first() or as_of
    has_opening = EggPOSOwnerCapitalTransaction.objects.filter(transaction_type="opening").exists()
    invested = money(EggPOSOwnerCapitalTransaction.objects.filter(
        transaction_type__in=["opening", "additional"]
    ).aggregate(total=Sum("amount"))["total"] or ZERO)
    withdrawals = money(EggPOSOwnerCapitalTransaction.objects.filter(
        transaction_type="withdrawal"
    ).aggregate(total=Sum("amount"))["total"] or ZERO)
    owner_loans_given = money(EggPOSOwnerCapitalTransaction.objects.filter(
        transaction_type="owner_loan"
    ).aggregate(total=Sum("amount"))["total"] or ZERO)
    owner_loans_repaid = money(EggPOSOwnerCapitalTransaction.objects.filter(
        transaction_type="loan_repayment"
    ).aggregate(total=Sum("amount"))["total"] or ZERO)
    net_capital = money(normal_account_balance("3000", as_of=as_of))
    owner_loan_balance = money(normal_account_balance("2040", as_of=as_of))
    return render(request, "api/egg_pos_owner_capital.html", {
        "transactions": transactions,
        "invested": invested,
        "withdrawals": withdrawals,
        "net_capital": net_capital,
        "owner_loans_given": owner_loans_given,
        "owner_loans_repaid": owner_loans_repaid,
        "owner_loan_balance": owner_loan_balance,
        "main_cash": money(normal_account_balance("1000", as_of=as_of)),
        "bank": money(normal_account_balance("1010", as_of=as_of)),
        "today": as_of,
        "suggested_date": suggested_date,
        "has_opening": has_opening,
        "transaction_types": EggPOSOwnerCapitalTransaction.TRANSACTION_TYPE_CHOICES,
        "cash_accounts": EggPOSOwnerCapitalTransaction.CASH_ACCOUNT_CHOICES,
    })


@login_required
def accounting_overview(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can view accounting reports.")
    ensure_default_accounts()
    start_date, end_date = _report_range(request)
    statement = build_income_statement(start_date, end_date)
    as_of = end_date
    summary = {
        "cash": money(normal_account_balance("1000", as_of=as_of)),
        "bank": money(normal_account_balance("1010", as_of=as_of)),
        "staff_cash": money(normal_account_balance("1040", as_of=as_of)),
        "receivables": money(normal_account_balance("1100", as_of=as_of)),
        "inventory": money(normal_account_balance("1200", as_of=as_of)),
        "supplier_payable": money(normal_account_balance("2000", as_of=as_of)),
        "farm_payable": money(normal_account_balance("2010", as_of=as_of)),
        "staff_reimbursements": money(normal_account_balance("2020", as_of=as_of)),
        "commission_payable": money(normal_account_balance("2030", as_of=as_of)),
        "owner_loan_payable": money(normal_account_balance("2040", as_of=as_of)),
        "owner_capital": money(normal_account_balance("3000", as_of=as_of)),
    }

    # Purchase-readiness intentionally excludes money still with sales staff/customers.
    # Owner loans are liabilities, but they are temporary funding provided specifically so
    # the business can use the cash. They therefore remain visible on the Balance Sheet
    # and Owner Position, but are not reserved from day-to-day purchase capacity unless
    # management actually repays them.
    immediate_payables = money(
        max(summary["supplier_payable"], ZERO)
        + max(summary["farm_payable"], ZERO)
        + max(summary["staff_reimbursements"], ZERO)
        + max(summary["commission_payable"], ZERO)
    )
    available_now = money(summary["cash"] + summary["bank"] - immediate_payables)
    after_staff_handover = money(available_now + summary["staff_cash"])
    after_customer_collection = money(after_staff_handover + summary["receivables"])
    cash_after_owner_loan_repayment = money(available_now - max(summary["owner_loan_payable"], ZERO))
    purchase_readiness = {
        "committed_payables": immediate_payables,
        "available_now": available_now,
        "after_staff_handover": after_staff_handover,
        "after_customer_collection": after_customer_collection,
        "owner_loan_outstanding": max(summary["owner_loan_payable"], ZERO),
        "cash_after_owner_loan_repayment": cash_after_owner_loan_repayment,
    }

    # Reconcile customer collections by custody so management can see where sales cash is.
    payment_lines = JournalLine.objects.filter(
        entry__module="egg_pos",
        entry__source_type="egg_pos_sale_payment",
        entry__entry_date__lte=as_of,
        account__code__in=["1000", "1010", "1040"],
    )
    def debit_for(code):
        return money(payment_lines.filter(account__code=code).aggregate(total=Sum("debit"))["total"] or ZERO)

    direct_cash = debit_for("1000")
    direct_bank = debit_for("1010")
    staff_gross_collections = debit_for("1040")
    staff_expenses_from_collection = money(JournalLine.objects.filter(
        entry__module="egg_pos",
        entry__source_type="egg_pos_expense",
        entry__entry_date__lte=as_of,
        account__code="1040",
    ).aggregate(total=Sum("credit"))["total"] or ZERO)
    staff_handovers = money(JournalLine.objects.filter(
        entry__module="egg_pos",
        entry__source_type="egg_pos_cash_settlement",
        entry__entry_date__lte=as_of,
        account__code="1040",
    ).aggregate(total=Sum("credit"))["total"] or ZERO)
    total_sales_to_date = money(normal_account_balance("4000", as_of=as_of))
    total_collected = money(direct_cash + direct_bank + staff_gross_collections)
    staff_accountable = money(staff_gross_collections - staff_expenses_from_collection)
    cash_reconciliation = {
        "sales": total_sales_to_date,
        "receivables": summary["receivables"],
        "collected": total_collected,
        "direct_cash": direct_cash,
        "direct_bank": direct_bank,
        "direct_company": money(direct_cash + direct_bank),
        "staff_gross_collections": staff_gross_collections,
        "staff_expenses": staff_expenses_from_collection,
        "staff_accountable": staff_accountable,
        "staff_handovers": staff_handovers,
        "staff_outstanding": summary["staff_cash"],
    }

    first_entry_date = JournalEntry.objects.filter(
        module="egg_pos", entry_date__lte=as_of
    ).order_by("entry_date").values_list("entry_date", flat=True).first() or as_of
    cumulative_statement = build_income_statement(first_entry_date, as_of)
    current_equity = money(summary["owner_capital"] + cumulative_statement["net_profit"])

    recent_entries = JournalEntry.objects.filter(module="egg_pos", entry_date__lte=as_of).prefetch_related("lines__account").order_by("-entry_date", "-id")[:20]
    return render(request, "api/egg_pos_accounting.html", {
        "start_date": start_date,
        "end_date": end_date,
        "statement": statement,
        "summary": summary,
        "purchase_readiness": purchase_readiness,
        "cash_reconciliation": cash_reconciliation,
        "cumulative_net_profit": cumulative_statement["net_profit"],
        "current_equity": current_equity,
        "capital_missing": summary["owner_capital"] == ZERO,
        "recent_entries": recent_entries,
    })


@login_required
def general_ledger(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can view the general ledger.")
    ensure_default_accounts()
    start_date, end_date = _report_range(request)
    accounts = list(ChartOfAccount.objects.filter(is_active=True).order_by("code"))
    selected_code = (request.GET.get("account") or (accounts[0].code if accounts else "1000")).strip()
    account = get_object_or_404(ChartOfAccount, code=selected_code)

    opening_qs = JournalLine.objects.filter(account=account, entry__module="egg_pos", entry__entry_date__lt=start_date)
    opening_totals = opening_qs.aggregate(debit=Sum("debit"), credit=Sum("credit"))
    raw_running = money(Decimal(opening_totals["debit"] or 0) - Decimal(opening_totals["credit"] or 0))
    opening_balance = raw_running if account.normal_balance == "debit" else money(-raw_running)

    rows = []
    for journal_line in account_activity(account, start_date=start_date, end_date=end_date):
        raw_running = money(raw_running + Decimal(journal_line.debit or 0) - Decimal(journal_line.credit or 0))
        display_balance = raw_running if account.normal_balance == "debit" else money(-raw_running)
        rows.append({"line": journal_line, "balance": display_balance})

    return render(request, "api/egg_pos_general_ledger.html", {
        "accounts": accounts,
        "account": account,
        "rows": rows,
        "opening_balance": opening_balance,
        "closing_balance": rows[-1]["balance"] if rows else opening_balance,
        "start_date": start_date,
        "end_date": end_date,
    })


@login_required
def cashbook(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can view the cashbook.")

    ensure_default_accounts()
    start_date, end_date = _report_range(request)
    account_filter = (request.GET.get("account") or "all").strip().lower()
    if account_filter == "cash":
        account_codes = ["1000"]
    elif account_filter == "bank":
        account_codes = ["1010"]
    else:
        account_filter = "all"
        account_codes = ["1000", "1010"]

    opening_totals = JournalLine.objects.filter(
        account__code__in=account_codes,
        entry__module="egg_pos",
        entry__entry_date__lt=start_date,
    ).aggregate(debit=Sum("debit"), credit=Sum("credit"))
    opening_balance = money(Decimal(opening_totals["debit"] or 0) - Decimal(opening_totals["credit"] or 0))

    running = opening_balance
    rows = []
    inflow_total = ZERO
    outflow_total = ZERO
    lines = JournalLine.objects.filter(
        account__code__in=account_codes,
        entry__module="egg_pos",
        entry__entry_date__gte=start_date,
        entry__entry_date__lte=end_date,
    ).select_related("entry", "account").order_by("entry__entry_date", "entry_id", "id")
    for journal_line in lines:
        inflow = money(journal_line.debit)
        outflow = money(journal_line.credit)
        inflow_total = money(inflow_total + inflow)
        outflow_total = money(outflow_total + outflow)
        running = money(running + inflow - outflow)
        rows.append({
            "line": journal_line,
            "inflow": inflow,
            "outflow": outflow,
            "balance": running,
        })

    return render(request, "api/egg_pos_cashbook.html", {
        "rows": list(reversed(rows)),
        "opening_balance": opening_balance,
        "closing_balance": running,
        "inflow_total": inflow_total,
        "outflow_total": outflow_total,
        "start_date": start_date,
        "end_date": end_date,
        "period_key": _report_period_key(request, start_date, end_date),
        "account_filter": account_filter,
    })


@login_required
def trial_balance(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can view the trial balance.")
    as_of = _parse_date(request.GET.get("as_of"), "As of date", default=timezone.localdate())
    rows, total_debit, total_credit = build_trial_balance(as_of)
    return render(request, "api/egg_pos_trial_balance.html", {
        "as_of": as_of,
        "rows": rows,
        "total_debit": total_debit,
        "total_credit": total_credit,
        "balanced": total_debit == total_credit,
    })


@login_required
def income_statement(request):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can view the income statement.")
    start_date, end_date = _report_range(request)
    statement = build_income_statement(start_date, end_date)
    return render(request, "api/egg_pos_income_statement.html", {
        "start_date": start_date,
        "end_date": end_date,
        "period_key": _report_period_key(request, start_date, end_date),
        "statement": statement,
    })


@login_required
def party_ledger(request, party_type, party_id):
    manage = can_manage(request.user)
    if not manage and not (party_type == "staff" and int(party_id) == request.user.id):
        return _deny(request, "You do not have access to this ledger.")

    start_date, end_date = _report_range(request)
    context = {"start_date": start_date, "end_date": end_date, "party_type": party_type}

    if party_type == "supplier":
        if not manage:
            return _deny(request)
        party = get_object_or_404(EggPOSSupplier, pk=party_id)
        lines = party_activity(party_type="supplier", party_id=party.id, start_date=start_date, end_date=end_date, account_codes=["2000"])
        context.update({"party": party, "party_label": party.name, "balance": money(gl_supplier_balance(party, as_of=end_date)), "lines": lines, "balance_label": "Amount Payable"})
    elif party_type == "customer":
        if not manage:
            return _deny(request)
        party = get_object_or_404(EggPOSCustomer, pk=party_id)
        lines = party_activity(party_type="customer", party_id=party.id, start_date=start_date, end_date=end_date, account_codes=["1100"])
        context.update({"party": party, "party_label": party.display_label, "balance": money(gl_customer_balance(party, as_of=end_date)), "lines": lines, "balance_label": "Amount Receivable"})
    elif party_type == "staff":
        party = get_object_or_404(User, pk=party_id)
        lines = party_activity(party_type="user", party_id=party.id, start_date=start_date, end_date=end_date)
        context.update({
            "party": party,
            "party_label": party.get_full_name().strip() or party.username,
            "lines": lines,
            "balance_label": "Cash Held",
            "balance": money(staff_cash_balance(party, as_of=end_date)),
            "reimbursement_balance": money(staff_reimbursement_balance(party, as_of=end_date)),
            "commission_balance": money(staff_commission_balance(party, as_of=end_date)),
        })
    else:
        return _deny(request, "Unknown ledger type.")

    return render(request, "api/egg_pos_party_ledger.html", context)


def _farm_transfer_is_editable(transfer):
    if transfer.is_voided or Decimal(transfer.amount_paid or 0) > ZERO:
        return False, "Only an unpaid, active transfer can be edited or voided."
    for item in transfer.items.select_related("lot").all():
        if item.lot_id and int(item.lot.quantity_remaining or 0) != int(item.lot.quantity_received or 0):
            return False, "This transfer stock has already been used in a sale, so it cannot be edited or voided. Reverse the related sale first."
    return True, ""


@login_required
@require_http_methods(["GET", "POST"])
def edit_farm_transfer(request, transfer_id):
    if not can_manage(request.user):
        return _deny(request, "Only Egg POS management can correct internal transfers.")
    transfer = get_object_or_404(EggPOSFarmTransfer.objects.prefetch_related("items__product", "items__lot", "payments"), pk=transfer_id)
    editable, reason = _farm_transfer_is_editable(transfer)
    if not editable:
        messages.error(request, reason)
        return redirect("egg_pos_farm_transfer_detail", transfer_id=transfer.id)

    batches = list(Batch.objects.filter(shed__shed_type="layer", is_active=True, status="active").select_related("shed").order_by("-start_date", "-id"))
    products = EggPOSProduct.objects.filter(is_active=True).order_by("name")
    old_qty = transfer.total_quantity
    for batch in batches:
        batch.pos_stock = farm_egg_stock(batch)
        if batch.id == transfer.batch_id:
            batch.pos_stock["available_for_edit"] = batch.pos_stock["available"] + old_qty
        else:
            batch.pos_stock["available_for_edit"] = batch.pos_stock["available"]

    if request.method == "POST":
        try:
            batch = get_object_or_404(Batch.objects.select_related("shed"), pk=request.POST.get("batch"), shed__shed_type="layer", is_active=True, status="active")
            transfer_date = _parse_date(request.POST.get("transfer_date"), "Transfer date")
            due_raw = (request.POST.get("payment_due_date") or "").strip()
            due_date = _parse_date(due_raw, "Payment due date") if due_raw else None
            if due_date and due_date < transfer_date:
                raise ValueError("Payment due date cannot be before the transfer date.")
            transport_cost = _parse_money(request.POST.get("transport_cost") or "0", "Transport cost", allow_zero=True)
            transport_method = (request.POST.get("transport_payment_method") or "cash").strip()
            if transport_method not in {v for v, _ in EggPOSFarmTransfer.TRANSPORT_PAYMENT_CHOICES}:
                raise ValueError("Select a valid transport payment source.")

            rows=[]; total_qty=0
            pids=request.POST.getlist("product_id"); qtys=request.POST.getlist("quantity"); costs=request.POST.getlist("unit_cost"); totals=request.POST.getlist("line_total_cost")
            for i,pid in enumerate(pids):
                if not pid: continue
                product=get_object_or_404(EggPOSProduct, pk=pid, is_active=True)
                qty=_parse_positive_int(qtys[i] if i < len(qtys) else None, "Quantity")
                traw=(totals[i] if i < len(totals) else "") or ""; uraw=(costs[i] if i < len(costs) else "") or ""
                if str(traw).strip():
                    line_cost=_parse_money(traw,"Line transfer cost"); unit=(Decimal(line_cost)/Decimal(qty)).quantize(UNIT_COST_QUANT)
                else: unit=_parse_unit_cost(uraw,"Farm transfer rate")
                rows.append((product,qty,unit)); total_qty += qty
            if not rows: raise ValueError("Add at least one product grading row.")
            available=farm_egg_stock(batch)["available"] + (old_qty if batch.id == transfer.batch_id else 0)
            if total_qty > available: raise ValueError(f"Only {available} farm eggs are available for this correction; {total_qty} requested.")
            transport_per=(Decimal(transport_cost)/Decimal(total_qty)).quantize(UNIT_COST_QUANT) if total_qty and transport_cost > ZERO else Decimal("0.000000")

            with transaction.atomic():
                for item in list(transfer.items.select_related("lot").all()):
                    if item.lot_id: item.lot.delete()
                transfer.items.all().delete()
                transfer.batch=batch; transfer.transfer_date=transfer_date; transfer.payment_due_date=due_date; transfer.transport_cost=transport_cost; transfer.transport_payment_method=transport_method; transfer.notes=(request.POST.get("notes") or "").strip()
                transfer.save(update_fields=["batch","transfer_date","payment_due_date","transport_cost","transport_payment_method","notes"])
                for number,(product,qty,unit) in enumerate(rows,start=1):
                    item=EggPOSFarmTransferItem.objects.create(transfer=transfer,product=product,quantity=qty,unit_cost=unit)
                    landed=(Decimal(unit)+transport_per).quantize(UNIT_COST_QUANT)
                    lot=EggPOSInventoryLot.objects.create(product=product,source_type="farm",farm_batch=batch,farm_transfer=transfer,lot_code=make_lot_code("RN",transfer.id,number),received_date=transfer_date,quantity_received=qty,quantity_remaining=qty,unit_cost=landed,notes=f"RayNoor corrected transfer {transfer.transfer_number} | Base Rs {unit:.4f}/egg + transport Rs {transport_per:.4f}/egg")
                    item.lot=lot; item.save(update_fields=["lot"])
                sync_farm_transfer(transfer)
            messages.success(request, f"{transfer.transfer_number} corrected successfully. Stock, farm payable and accounting were updated together.")
            return redirect("egg_pos_farm_transfer_detail", transfer_id=transfer.id)
        except Exception as error: messages.error(request, str(error))

    return render(request,"api/egg_pos_farm_transfer_edit.html",{"transfer":transfer,"batches":batches,"products":products,"transport_methods":EggPOSFarmTransfer.TRANSPORT_PAYMENT_CHOICES})


@login_required
@require_POST
def void_farm_transfer(request, transfer_id):
    if not can_manage(request.user): return _deny(request, "Only Egg POS management can void internal transfers.")
    transfer=get_object_or_404(EggPOSFarmTransfer.objects.prefetch_related("items__lot","payments"),pk=transfer_id)
    editable, reason=_farm_transfer_is_editable(transfer)
    if not editable:
        messages.error(request, reason); return redirect("egg_pos_farm_transfer_detail",transfer_id=transfer.id)
    reason_text=(request.POST.get("reason") or "Entry made in error").strip()[:255]
    with transaction.atomic():
        for item in list(transfer.items.select_related("lot").all()):
            if item.lot_id: item.lot.delete()
        JournalEntry.objects.filter(source_key=f"egg_pos:farm_transfer:{transfer.id}").delete()
        transfer.is_voided=True; transfer.void_reason=reason_text; transfer.voided_at=timezone.now(); transfer.voided_by=request.user
        transfer.save(update_fields=["is_voided","void_reason","voided_at","voided_by"])
    messages.success(request,f"{transfer.transfer_number} voided. Its POS stock, farm payable and accounting effect were removed.")
    return redirect("egg_pos_farm_transfer_detail",transfer_id=transfer.id)


@login_required
@require_http_methods(['GET', 'POST'])
def transfer_funds(request):
    """Admin-only reclassification between existing Egg POS cash/bank accounts."""
    from uuid import uuid4
    from django.core.cache import cache
    from api.models.accounting import EggPOSFundsTransfer
    from api.services.egg_pos_fund_transfers import create_fund_transfer, void_fund_transfer

    if not _invoice_admin(request):
        return _deny(request, 'Only a Django admin may transfer company cash or bank funds.')

    if request.method == 'POST':
        key = f'eggpos:fundtransfer:auth:{request.user.pk}'
        failed = cache.get(key, 0)
        if failed >= 5:
            messages.error(request, 'Too many incorrect password attempts. Please wait 15 minutes.')
            return redirect('egg_pos_transfer_funds')
        if not request.user.check_password(request.POST.get('admin_password') or ''):
            cache.set(key, failed + 1, 15 * 60)
            messages.error(request, 'Incorrect admin password. No cash or bank balances were changed.')
            return redirect('egg_pos_transfer_funds')
        cache.delete(key)

        try:
            action = (request.POST.get('action') or 'create').strip().lower()
            if action == 'create':
                import uuid
                token = uuid.UUID(request.POST.get('request_token') or '')
                amount = _parse_money(request.POST.get('amount'), 'Transfer amount')
                transfer, created = create_fund_transfer(
                    user=request.user,
                    direction=request.POST.get('direction'), amount=amount,
                    reference=(request.POST.get('reference') or '').strip(),
                    notes=(request.POST.get('notes') or '').strip(),
                    request_token=token,
                )
                if created:
                    messages.success(request, f'FT-{transfer.pk:06d} recorded: Rs {amount:,.2f}. Cash and bank updated together.')
                else:
                    messages.info(request, 'This transfer was already recorded. No duplicate was created.')
            elif action == 'void':
                transfer = void_fund_transfer(
                    user=request.user, transfer_id=int(request.POST.get('transfer_id') or 0),
                    reason=request.POST.get('void_reason') or '',
                )
                messages.success(request, f'FT-{transfer.pk:06d} voided. Its original cash/bank movement has been reversed.')
            else:
                raise ValueError('Unrecognized transfer action.')
        except (ValueError, TypeError, OverflowError, EggPOSFundsTransfer.DoesNotExist) as error:
            messages.error(request, str(error) or 'Transfer could not be processed.')
        return redirect('egg_pos_transfer_funds')

    ensure_default_accounts()
    return render(request, 'api/egg_pos_transfer_funds.html', {
        'main_cash': money(normal_account_balance('1000')),
        'bank': money(normal_account_balance('1010')),
        'today': timezone.localdate(),
        'request_token': str(uuid4()),
        'transfers': EggPOSFundsTransfer.objects.select_related('created_by', 'voided_by')[:100],
    })
