from decimal import Decimal
from uuid import uuid4

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone

from api.models.sensor import Batch


MONEY_ZERO = Decimal("0.00")


class RetailProductCategory(models.Model):
    code = models.SlugField(max_length=40, unique=True)
    name = models.CharField(max_length=80, unique=True)
    is_active = models.BooleanField(default=True)

    class Meta:
        ordering = ['name']
        verbose_name_plural = 'Retail product categories'

    def __str__(self):
        return self.name

    @classmethod
    def options(cls, active_only=False):
        qs = cls.objects.all()
        if active_only:
            qs = qs.filter(is_active=True)
        return list(qs.values_list('code', 'name'))


class EggPOSProduct(models.Model):
    CATEGORY_CHOICES = [('egg', 'Eggs'), ('ghee', 'Desi Ghee'), ('honey', 'Honey')]
    category = models.CharField(max_length=40, default='egg', db_index=True)

    def get_category_display(self):
        return RetailProductCategory.objects.filter(code=self.category).values_list('name', flat=True).first() or self.category

    @property
    def is_egg(self):
        return self.category == 'egg'

    @property
    def stock_unit(self):
        return 'egg' if self.is_egg else 'jar'

    @property
    def stock_unit_plural(self):
        return 'eggs' if self.is_egg else 'jars'

    @property
    def retail_pack_noun(self):
        """Customer-facing unit only; never use for stock or journal calculations."""
        if self.is_egg:
            return 'egg'
        import re
        recipe = getattr(self, 'retail_packing_recipe', None)
        material = recipe.primary_packaging_material if recipe else None
        if material:
            # Prefer the actual material name; SKU is a secondary hint.
            for value in (material.name, material.code):
                match = re.search(r'\b(pouch|bottle|tub|bag|jar|box|tin|sachet|packet|carton|container)s?\b', value.lower().replace('_', ' '))
                if match and match.group(1) != 'container':
                    return match.group(1)
        return {'honey': 'jar', 'ghee': 'jar', 'spices': 'pouch',
                'butter': 'tub', 'oils': 'bottle', 'flour': 'bag'}.get(self.category, 'pack')

    def retail_quantity_label(self, count):
        noun = self.retail_pack_noun
        plural = {'pouch': 'pouches', 'box': 'boxes'}.get(noun, noun + 's')
        return f'{count} {noun if count == 1 else plural}'

    @property
    def size_label(self):
        if not self.weight_grams:
            return ''
        grams = int(self.weight_grams)
        return f'{grams / 1000:g}kg' if grams >= 1000 and grams % 1000 == 0 else f'{self.weight_grams:g}g'

    name = models.CharField(max_length=120, unique=True)
    sku = models.CharField(max_length=40, unique=True)
    # Source SKU -> primary sellable product. Inventory remains on its actual SKU.
    # Leave blank for a normal standalone product or for a primary selling SKU.
    selling_product = models.ForeignKey(
        'self', null=True, blank=True, on_delete=models.PROTECT,
        related_name='source_skus',
        help_text='Optional: combine this source SKU under another product for POS and online sales.',
    )
    weight_grams = models.DecimalField(max_digits=6, decimal_places=1, null=True, blank=True)
    default_sale_price = models.DecimalField(max_digits=10, decimal_places=2, default=MONEY_ZERO)
    low_stock_eggs = models.PositiveIntegerField(default=100)
    is_active = models.BooleanField(default=True)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        verbose_name = "Egg POS Product"
        verbose_name_plural = "Egg POS Products"

    def __str__(self):
        return f"{self.name} ({self.sku})"


class EggPOSSupplier(models.Model):
    name = models.CharField(max_length=150, unique=True)
    phone = models.CharField(max_length=40, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "id"]
        verbose_name = "Egg POS Supplier"
        verbose_name_plural = "Egg POS Suppliers"

    def __str__(self):
        return self.name




class EggPOSCustomer(models.Model):
    name = models.CharField(max_length=150)
    company_name = models.CharField(max_length=150, blank=True)
    phone = models.CharField(max_length=40, blank=True)
    address = models.TextField(blank=True)
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="egg_pos_customers_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["name", "company_name", "id"]
        verbose_name = "Egg POS Customer"
        verbose_name_plural = "Egg POS Customers"

    @property
    def display_label(self):
        if self.company_name:
            return f"{self.name} — {self.company_name}"
        return self.name

    def __str__(self):
        return self.display_label


class EggPOSUserAccess(models.Model):
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="egg_pos_access",
    )
    can_sell = models.BooleanField(default=True)
    can_manage = models.BooleanField(default=False)
    is_active = models.BooleanField(default=True)
    commission_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=MONEY_ZERO,
        help_text="Percentage of commissionable profit earned by this salesperson.",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Egg POS User Access"
        verbose_name_plural = "Egg POS User Access"

    def __str__(self):
        return f"{self.user.username} - Egg POS"


class EggPOSPurchase(models.Model):
    TRANSPORT_PAYMENT_CHOICES = [
        ("cash", "Company Cash"),
        ("bank_transfer", "Bank Transfer"),
        ("supplier_payable", "Add to Supplier Payable"),
        ("other", "Other Company Payment"),
    ]

    supplier = models.ForeignKey(
        EggPOSSupplier,
        on_delete=models.PROTECT,
        related_name="egg_pos_purchases",
    )
    purchase_date = models.DateField(default=timezone.localdate)
    reference = models.CharField(max_length=120, blank=True)
    transport_cost = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    transport_payment_method = models.CharField(
        max_length=30,
        choices=TRANSPORT_PAYMENT_CHOICES,
        default="cash",
    )
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="egg_pos_purchases_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    is_voided = models.BooleanField(default=False)
    void_reason = models.CharField(max_length=500, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="egg_pos_purchases_voided",
    )

    class Meta:
        ordering = ["-purchase_date", "-id"]

    def __str__(self):
        return f"Purchase #{self.id or '-'} - {self.supplier}"

    @property
    def total_amount(self):
        """Base supplier invoice value, excluding inbound transport."""
        return sum((item.line_total for item in self.items.all()), MONEY_ZERO)

    @property
    def landed_total(self):
        return Decimal(self.total_amount or 0) + Decimal(self.transport_cost or 0) + Decimal(self.sticker_total or 0)

    @property
    def sticker_total(self):
        return sum((Decimal(item.sticker_cost_total or 0) for item in self.items.all()), MONEY_ZERO)

    @property
    def amount_paid(self):
        if not self.pk:
            return MONEY_ZERO
        return sum((Decimal(payment.amount or 0) for payment in self.payments.all()), MONEY_ZERO)

    @property
    def balance_due(self):
        if self.is_voided:
            return MONEY_ZERO
        payable = Decimal(self.total_amount or 0)
        if self.transport_payment_method == "supplier_payable":
            payable += Decimal(self.transport_cost or 0)
        return max(payable - Decimal(self.amount_paid or 0), MONEY_ZERO)

    @property
    def payable_total(self):
        total = Decimal(self.total_amount or 0)
        if self.transport_payment_method == "supplier_payable":
            total += Decimal(self.transport_cost or 0)
        return total

    @property
    def payment_status(self):
        if self.is_voided:
            return "voided"
        paid = Decimal(self.amount_paid or 0)
        total = Decimal(self.payable_total or 0)
        if total <= MONEY_ZERO or paid >= total:
            return "paid"
        return "partial" if paid > MONEY_ZERO else "unpaid"

    @property
    def payment_status_label(self):
        return {
            "paid": "Paid",
            "partial": "Partially Paid",
            "unpaid": "Unpaid",
            "voided": "Voided",
        }[self.payment_status]


class EggPOSFarmTransfer(models.Model):
    TRANSPORT_PAYMENT_CHOICES = [
        ("cash", "Company Cash"),
        ("bank_transfer", "Bank Transfer"),
        ("other", "Other Company Payment"),
    ]

    batch = models.ForeignKey(
        Batch,
        on_delete=models.PROTECT,
        related_name="egg_pos_transfers",
    )
    transfer_number = models.CharField(max_length=30, unique=True, null=True, blank=True)
    transfer_date = models.DateField(default=timezone.localdate)
    payment_due_date = models.DateField(null=True, blank=True)
    transport_cost = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    transport_payment_method = models.CharField(
        max_length=30,
        choices=TRANSPORT_PAYMENT_CHOICES,
        default="cash",
    )
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="egg_pos_farm_transfers_created",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    is_voided = models.BooleanField(default=False)
    void_reason = models.CharField(max_length=255, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    voided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True,
        related_name="egg_pos_farm_transfers_voided",
    )

    class Meta:
        ordering = ["-transfer_date", "-id"]

    def clean(self):
        super().clean()
        if self.batch_id and self.batch.shed.shed_type != "layer":
            raise ValidationError({"batch": "Farm egg transfer requires a Layer shed batch."})

    @property
    def total_quantity(self):
        return sum((int(item.quantity or 0) for item in self.items.all()), 0)

    @property
    def total_amount(self):
        """Internal amount payable to RayNoor Egg Production, excluding transport."""
        return sum((item.line_total for item in self.items.all()), MONEY_ZERO)

    @property
    def landed_total(self):
        return Decimal(self.total_amount or 0) + Decimal(self.transport_cost or 0)

    @property
    def amount_paid(self):
        if not self.pk:
            return MONEY_ZERO
        return sum((Decimal(payment.amount or 0) for payment in self.payments.all()), MONEY_ZERO)

    @property
    def balance_due(self):
        if self.is_voided:
            return MONEY_ZERO
        return max(Decimal(self.total_amount or 0) - Decimal(self.amount_paid or 0), MONEY_ZERO)

    @property
    def payment_status(self):
        paid = Decimal(self.amount_paid or 0)
        total = Decimal(self.total_amount or 0)
        if total <= MONEY_ZERO or paid >= total:
            return "paid"
        return "partial" if paid > MONEY_ZERO else "unpaid"

    @property
    def payment_status_label(self):
        return {
            "paid": "Paid",
            "partial": "Partially Paid",
            "unpaid": "Unpaid",
        }[self.payment_status]

    def __str__(self):
        return self.transfer_number or f"Farm Egg Transfer #{self.id or '-'}"


class EggPOSFarmTransferPayment(models.Model):
    PAYMENT_METHOD_CHOICES = [
        ("cash", "Cash"),
        ("bank_transfer", "Bank Transfer"),
        ("easypaisa", "Easypaisa"),
        ("jazzcash", "JazzCash"),
        ("other", "Other"),
    ]

    transfer = models.ForeignKey(
        EggPOSFarmTransfer,
        on_delete=models.CASCADE,
        related_name="payments",
    )
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    payment_method = models.CharField(
        max_length=30,
        choices=PAYMENT_METHOD_CHOICES,
        default="bank_transfer",
    )
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_farm_transfer_payments_recorded",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["payment_date", "id"]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Payment amount must be greater than zero."})

    def __str__(self):
        return f"{self.transfer.transfer_number or self.transfer_id} - Rs {self.amount}"


class EggPOSInventoryLot(models.Model):
    SOURCE_CHOICES = [
        ("purchase", "Purchased Eggs"),
        ("farm", "RayNoor Farm Eggs"),
        ("packing", "Packed at RayNoor"),
    ]

    product = models.ForeignKey(
        EggPOSProduct,
        on_delete=models.PROTECT,
        related_name="inventory_lots",
    )
    source_type = models.CharField(max_length=20, choices=SOURCE_CHOICES)
    supplier = models.ForeignKey(
        EggPOSSupplier,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="egg_pos_inventory_lots",
    )
    farm_batch = models.ForeignKey(
        Batch,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="egg_pos_inventory_lots",
    )
    purchase = models.ForeignKey(
        EggPOSPurchase,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="inventory_lots",
    )
    farm_transfer = models.ForeignKey(
        EggPOSFarmTransfer,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="inventory_lots",
    )
    lot_code = models.CharField(max_length=60, unique=True)
    received_date = models.DateField(default=timezone.localdate)
    expiry_date = models.DateField(null=True, blank=True)
    quantity_received = models.PositiveIntegerField()
    quantity_remaining = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=14, decimal_places=6)
    notes = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["received_date", "id"]

    def clean(self):
        super().clean()
        if self.quantity_received <= 0:
            raise ValidationError({"quantity_received": "Quantity must be greater than zero."})
        if self.quantity_remaining < 0 or self.quantity_remaining > self.quantity_received:
            raise ValidationError({"quantity_remaining": "Remaining quantity is invalid."})
        if self.unit_cost is None or self.unit_cost < 0:
            raise ValidationError({"unit_cost": "Unit cost cannot be negative."})
        if self.source_type == "purchase" and not self.supplier_id:
            raise ValidationError({"supplier": "Purchased egg lots require a supplier."})
        if self.source_type == "farm" and not self.farm_batch_id:
            raise ValidationError({"farm_batch": "Farm egg lots require a Layer batch."})

    @property
    def stock_value(self):
        return Decimal(self.quantity_remaining or 0) * Decimal(self.unit_cost or 0)

    def __str__(self):
        return f"{self.lot_code} - {self.product.name} - {self.quantity_remaining} eggs"


class EggPOSPurchaseItem(models.Model):
    purchase = models.ForeignKey(EggPOSPurchase, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(EggPOSProduct, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=14, decimal_places=6)
    # RayNoor adhesive labels/stickers are paid separately from the supplier invoice.
    sticker_cost_total = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    lot = models.OneToOneField(
        EggPOSInventoryLot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="purchase_item",
    )

    @property
    def line_total(self):
        return Decimal(self.quantity or 0) * Decimal(self.unit_cost or 0)

    def __str__(self):
        return f"{self.product.name} x {self.quantity}"


class EggPOSFarmTransferItem(models.Model):
    transfer = models.ForeignKey(EggPOSFarmTransfer, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(EggPOSProduct, on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(
        max_digits=14,
        decimal_places=6,
        help_text="Base transfer cost per egg before inbound transport allocation.",
    )
    lot = models.OneToOneField(
        EggPOSInventoryLot,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="farm_transfer_item",
    )

    @property
    def line_total(self):
        return Decimal(self.quantity or 0) * Decimal(self.unit_cost or 0)

    def __str__(self):
        return f"{self.product.name} x {self.quantity}"


class EggPOSSale(models.Model):
    PAYMENT_METHOD_CHOICES = [
        ("cash", "Cash"),
        ("bank_transfer", "Bank Transfer"),
        ("credit", "Credit"),
        ("other", "Other"),
    ]

    sale_number = models.CharField(max_length=40, unique=True, null=True, blank=True)
    sale_date = models.DateField(default=timezone.localdate)
    customer = models.ForeignKey(
        EggPOSCustomer,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="sales",
    )
    customer_name = models.CharField(max_length=150, blank=True)
    customer_phone = models.CharField(max_length=40, blank=True)
    payment_method = models.CharField(max_length=20, choices=PAYMENT_METHOD_CHOICES, default="cash")
    credit_due_date = models.DateField(null=True, blank=True)
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    net_total = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    cogs_total = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    profit_total = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    notes = models.TextField(blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_sales",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    is_reversed = models.BooleanField(default=False)
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="egg_pos_sales_reversed",
    )
    reversal_reason = models.CharField(max_length=255, blank=True)

    class Meta:
        ordering = ["-sale_date", "-id"]

    def __str__(self):
        return self.sale_number or f"Egg POS Sale #{self.id or '-'}"

    @property
    def amount_paid(self):
        if self.is_reversed:
            return MONEY_ZERO
        if not self.pk:
            return MONEY_ZERO
        return sum((Decimal(payment.amount or 0) for payment in self.payments.all()), MONEY_ZERO)

    @property
    def balance_due(self):
        if self.is_reversed:
            return MONEY_ZERO
        return max(Decimal(self.net_total or 0) - Decimal(self.amount_paid or 0), MONEY_ZERO)

    @property
    def payment_status(self):
        if self.is_reversed:
            return "reversed"
        paid = Decimal(self.amount_paid or 0)
        total = Decimal(self.net_total or 0)
        if total <= MONEY_ZERO or paid >= total:
            return "paid"
        return "partial" if paid > MONEY_ZERO else "unpaid"

    @property
    def payment_status_label(self):
        return {"paid": "Paid", "partial": "Partially Paid", "unpaid": "Unpaid / Credit", "reversed": "Reversed"}[self.payment_status]


class EggPOSSalePayment(models.Model):
    PAYMENT_METHOD_CHOICES = [
        ("cash", "Cash"),
        ("bank_transfer", "Bank Transfer"),
        ("easypaisa", "Easypaisa"),
        ("jazzcash", "JazzCash"),
        ("other", "Other"),
    ]
    sale = models.ForeignKey(EggPOSSale, on_delete=models.CASCADE, related_name="payments")
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    payment_method = models.CharField(max_length=30, choices=PAYMENT_METHOD_CHOICES, default="cash")
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="egg_pos_sale_payments_recorded")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["payment_date", "id"]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Payment amount must be greater than zero."})

    def __str__(self):
        return f"{self.sale.sale_number} - Rs {self.amount}"


class EggPOSSaleItem(models.Model):
    SALE_UNIT_CHOICES = [
        ("egg", "Loose Egg"),
        ("jar", "Sealed Jar"),
        ("dozen", "Dozen (12 eggs)"),
        ("tray", "Tray (30 eggs)"),
        ("crate", "Paiti / Crate (360 eggs)"),
    ]

    sale = models.ForeignKey(EggPOSSale, on_delete=models.CASCADE, related_name="items")
    product = models.ForeignKey(EggPOSProduct, on_delete=models.PROTECT)
    # Physical inventory quantity is ALWAYS stored as individual eggs so FIFO/COGS
    # remains exact irrespective of how the salesperson quoted the sale.
    quantity = models.PositiveIntegerField()
    # Snapshot of the selling unit used on the invoice. Legacy rows use loose eggs.
    sale_unit = models.CharField(max_length=20, choices=SALE_UNIT_CHOICES, default="egg")
    unit_count = models.PositiveIntegerField(default=1)
    unit_size = models.PositiveIntegerField(default=1)
    unit_rate = models.DecimalField(max_digits=12, decimal_places=2, default=MONEY_ZERO)
    # Compatibility field: effective selling price per egg. New invoices should show
    # unit_rate + sale_unit because pack prices may not divide evenly per egg.
    unit_price = models.DecimalField(max_digits=10, decimal_places=2)
    line_total = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    cogs_amount = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)

    @property
    def gross_profit_before_sale_discount(self):
        return Decimal(self.line_total or 0) - Decimal(self.cogs_amount or 0)

    @property
    def sale_unit_short_label(self):
        return {
            "egg": "egg",
            "jar": self.product.retail_pack_noun,
            "dozen": "dozen",
            "tray": "tray",
            "crate": "paiti / crate",
        }.get(self.sale_unit, "egg")

    @property
    def display_sale_quantity(self):
        count = int(self.unit_count or 0)
        label = self.sale_unit_short_label
        if self.sale_unit in ("egg", "jar"):
            return self.product.retail_quantity_label(count) if self.sale_unit == "jar" else f"{count} {'egg' if count == 1 else 'eggs'}"
        if count != 1:
            if self.sale_unit == "dozen":
                label = "dozen"
            elif self.sale_unit == "tray":
                label = "trays"
            else:
                label = "paiti / crates"
        return f"{count} {label} ({self.quantity} eggs)"

    def __str__(self):
        return f"{self.product.name} - {self.display_sale_quantity}"


class EggPOSSaleAllocation(models.Model):
    sale_item = models.ForeignKey(
        EggPOSSaleItem,
        on_delete=models.CASCADE,
        related_name="lot_allocations",
    )
    lot = models.ForeignKey(
        EggPOSInventoryLot,
        on_delete=models.PROTECT,
        related_name="sale_allocations",
    )
    quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=14, decimal_places=6)
    cogs_amount = models.DecimalField(max_digits=14, decimal_places=2)

    class Meta:
        ordering = ["lot__received_date", "lot_id"]

    def __str__(self):
        return f"{self.sale_item} <- {self.lot.lot_code}"


class EggPOSSupplierPayment(models.Model):
    PAYMENT_METHOD_CHOICES = [
        ("cash", "Cash"),
        ("bank_transfer", "Bank Transfer"),
        ("easypaisa", "Easypaisa"),
        ("jazzcash", "JazzCash"),
        ("other", "Other"),
    ]

    supplier = models.ForeignKey(
        EggPOSSupplier,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    purchase = models.ForeignKey(
        EggPOSPurchase,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="payments",
        help_text="Optional purchase invoice this payment relates to.",
    )
    material_purchase = models.ForeignKey(
        "api.RetailInputLot", on_delete=models.PROTECT, null=True, blank=True,
        related_name="supplier_payments",
    )
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    payment_method = models.CharField(max_length=30, choices=PAYMENT_METHOD_CHOICES, default="cash")
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_supplier_payments_recorded",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["payment_date", "id"]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Payment amount must be greater than zero."})
        if self.purchase_id and self.supplier_id and self.purchase.supplier_id != self.supplier_id:
            raise ValidationError({"purchase": "Selected purchase belongs to a different supplier."})

        if self.purchase_id and self.material_purchase_id:
            raise ValidationError("Select only one purchase invoice.")
        if self.material_purchase_id and (
            self.material_purchase.supplier_id != self.supplier_id
            or self.material_purchase.payment_method != "payable"
            or self.material_purchase.reversed_at is not None
        ):
            raise ValidationError("Select an unpaid material receipt belonging to this supplier.")

    def __str__(self):
        return f"{self.supplier.name} - Rs {self.amount}"


class EggPOSExpense(models.Model):
    EXPENSE_TYPE_CHOICES = [
        ("fuel", "Fuel"),
        ("delivery", "Delivery / Rider"),
        ("toll_parking", "Toll / Parking"),
        ("packaging", "Packaging"),
        ("other", "Other Selling Expense"),
    ]
    PAYMENT_SOURCE_CHOICES = [
        ("sales_collection", "Deduct from Sales Collection"),
        ("personal", "Paid Personally - Reimburse Staff"),
        ("company_cash", "Paid by Company Cash"),
        ("company_bank", "Paid by Company Bank"),
    ]
    STATUS_CHOICES = [
        ("pending", "Pending Approval"),
        ("approved", "Approved"),
        ("rejected", "Rejected"),
    ]

    expense_date = models.DateField(default=timezone.localdate)
    expense_type = models.CharField(max_length=30, choices=EXPENSE_TYPE_CHOICES, default="fuel")
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    used_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_expenses_used",
        help_text="Salesperson/staff member whose selling activity used this expense.",
    )
    payment_source = models.CharField(
        max_length=30,
        choices=PAYMENT_SOURCE_CHOICES,
        default="sales_collection",
    )
    affects_commission = models.BooleanField(default=True)
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    entered_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_expenses_entered",
    )
    approved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="egg_pos_expenses_approved",
    )
    approved_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-expense_date", "-id"]
        indexes = [
            models.Index(fields=["used_by", "expense_date", "status"], name="api_exp_user_date_idx"),
        ]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Expense amount must be greater than zero."})

    def __str__(self):
        return f"{self.get_expense_type_display()} - {self.used_by.username} - Rs {self.amount}"


class EggPOSCashSettlement(models.Model):
    DESTINATION_CHOICES = [
        ("cash", "Main Cash"),
        ("bank_transfer", "Bank"),
    ]

    salesperson = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_cash_settlements",
    )
    settlement_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    destination = models.CharField(max_length=30, choices=DESTINATION_CHOICES, default="cash")
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_cash_settlements_recorded",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-settlement_date", "-id"]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Settlement amount must be greater than zero."})

    def __str__(self):
        return f"{self.salesperson.username} settlement - Rs {self.amount}"


class EggPOSCashHandoverRequest(models.Model):
    STATUS_CHOICES = [
        ("pending", "Pending Confirmation"),
        ("confirmed", "Confirmed"),
        ("rejected", "Rejected"),
    ]

    salesperson = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_cash_handover_requests",
    )
    handover_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    destination = models.CharField(
        max_length=30,
        choices=EggPOSCashSettlement.DESTINATION_CHOICES,
        default="cash",
    )
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending")
    submitted_at = models.DateTimeField(auto_now_add=True)
    reviewed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="egg_pos_cash_handover_requests_reviewed",
    )
    reviewed_at = models.DateTimeField(null=True, blank=True)
    rejection_reason = models.CharField(max_length=255, blank=True)
    settlement = models.OneToOneField(
        EggPOSCashSettlement,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="handover_request",
    )

    class Meta:
        ordering = ["-handover_date", "-id"]
        indexes = [
            models.Index(fields=["salesperson", "status", "handover_date"], name="api_cashreq_user_idx"),
        ]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Handover amount must be greater than zero."})

    def __str__(self):
        return f"{self.salesperson.username} handover request - Rs {self.amount}"


class EggPOSCommissionPeriod(models.Model):
    salesperson = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_commission_periods",
    )
    period_start = models.DateField()
    period_end = models.DateField()
    sales_revenue = models.DecimalField(max_digits=16, decimal_places=2, default=MONEY_ZERO)
    cogs = models.DecimalField(max_digits=16, decimal_places=2, default=MONEY_ZERO)
    selling_expenses = models.DecimalField(max_digits=16, decimal_places=2, default=MONEY_ZERO)
    commissionable_profit = models.DecimalField(max_digits=16, decimal_places=2, default=MONEY_ZERO)
    commission_percent = models.DecimalField(max_digits=5, decimal_places=2, default=MONEY_ZERO)
    commission_amount = models.DecimalField(max_digits=16, decimal_places=2, default=MONEY_ZERO)
    # Historic periods default to zero. Only NEW posted periods carry losses forward.
    loss_carry_in = models.DecimalField(max_digits=16, decimal_places=2, default=MONEY_ZERO)
    loss_carry_out = models.DecimalField(max_digits=16, decimal_places=2, default=MONEY_ZERO)
    notes = models.TextField(blank=True)
    posted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_commissions_posted",
    )
    posted_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-period_end", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["salesperson", "period_start", "period_end"],
                name="uniq_egg_pos_commission_period",
            ),
        ]

    def clean(self):
        super().clean()
        if self.period_end and self.period_start and self.period_end < self.period_start:
            raise ValidationError({"period_end": "Period end cannot be before period start."})
        if self.commission_percent < MONEY_ZERO or self.commission_percent > Decimal("100.00"):
            raise ValidationError({"commission_percent": "Commission must be between 0% and 100%."})

    @property
    def amount_paid(self):
        if not self.pk:
            return MONEY_ZERO
        # Both historical period-linked cash payments and the new commission
        # advance allocations settle earned commission. Never count an advance
        # payment itself until an allocation has been posted to this period.
        legacy_paid = sum((Decimal(p.amount or 0) for p in self.payments.all()), MONEY_ZERO)
        allocated = sum((Decimal(a.amount or 0) for a in self.advance_allocations.all()), MONEY_ZERO)
        return legacy_paid + allocated

    @property
    def balance_due(self):
        return max(Decimal(self.commission_amount or 0) - Decimal(self.amount_paid or 0), MONEY_ZERO)

    @property
    def payment_status(self):
        if self.balance_due <= MONEY_ZERO:
            return "paid"
        if self.amount_paid > MONEY_ZERO:
            return "partial"
        return "unpaid"

    def __str__(self):
        return f"{self.salesperson.username} {self.period_start} to {self.period_end}"


class EggPOSCommissionPayment(models.Model):
    PAYMENT_METHOD_CHOICES = [
        ("cash", "Cash"),
        ("bank_transfer", "Bank Transfer"),
        ("easypaisa", "Easypaisa"),
        ("jazzcash", "JazzCash"),
        ("other", "Other"),
    ]

    commission = models.ForeignKey(
        EggPOSCommissionPeriod,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    payment_method = models.CharField(max_length=30, choices=PAYMENT_METHOD_CHOICES, default="bank_transfer")
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_commission_payments_recorded",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["payment_date", "id"]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Payment amount must be greater than zero."})

    def __str__(self):
        return f"{self.commission.salesperson.username} commission payment - Rs {self.amount}"

class EggPOSCommissionAdvancePayment(models.Model):
    """Cash actually paid to a salesperson, allocated to commission separately.

    The entire payment is initially an advance asset, even if some is immediately
    applied to earned commission, so the bank/cash journal is always made once.
    """
    salesperson = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="egg_pos_commission_advance_payments",
    )
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    transferred_to_salary = models.DecimalField(max_digits=14, decimal_places=2, default=MONEY_ZERO)
    payment_method = models.CharField(
        max_length=30, choices=EggPOSCommissionPayment.PAYMENT_METHOD_CHOICES,
        default="bank_transfer",
    )
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    request_token = models.CharField(max_length=36, unique=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT,
        related_name="egg_pos_commission_advances_recorded",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["payment_date", "id"]

    @property
    def allocated_amount(self):
        if not self.pk:
            return MONEY_ZERO
        return sum((Decimal(row.amount or 0) for row in self.allocations.all()), MONEY_ZERO)

    @property
    def advance_remaining(self):
        return max(Decimal(self.amount or 0) - self.allocated_amount - self.transferred_to_salary, MONEY_ZERO)

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Payment must be greater than zero."})


class EggPOSCommissionAdvanceAllocation(models.Model):
    """An auditable advance credit applied to one earned commission period."""
    payment = models.ForeignKey(
        EggPOSCommissionAdvancePayment, on_delete=models.PROTECT,
        related_name="allocations",
    )
    commission = models.ForeignKey(
        EggPOSCommissionPeriod, on_delete=models.PROTECT,
        related_name="advance_allocations",
    )
    amount = models.DecimalField(max_digits=14, decimal_places=2)
    applied_date = models.DateField(default=timezone.localdate)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["applied_date", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["payment", "commission"],
                name="uniq_egg_pos_advance_alloc_per_period",
            ),
        ]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Allocation amount must be positive."})
        if self.payment_id and self.commission_id and self.payment.salesperson_id != self.commission.salesperson_id:
            raise ValidationError("Advance and posted commission must belong to the same salesperson.")


class EggPOSOwnerCapitalTransaction(models.Model):
    TRANSACTION_TYPE_CHOICES = [
        ("opening", "Opening Owner Capital"),
        ("additional", "Additional Owner Investment"),
        ("withdrawal", "Owner Withdrawal / Drawings"),
        ("owner_loan", "Owner Loan to Business"),
        ("loan_repayment", "Repay Owner Loan"),
    ]
    CASH_ACCOUNT_CHOICES = [
        ("cash", "Main Cash"),
        ("bank", "Bank / Digital"),
    ]

    transaction_date = models.DateField(default=timezone.localdate)
    transaction_type = models.CharField(max_length=20, choices=TRANSACTION_TYPE_CHOICES, default="opening")
    amount = models.DecimalField(max_digits=16, decimal_places=2)
    cash_account = models.CharField(max_length=20, choices=CASH_ACCOUNT_CHOICES, default="cash")
    reference = models.CharField(max_length=120, blank=True)
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="egg_pos_owner_capital_transactions_recorded",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-transaction_date", "-id"]

    def clean(self):
        super().clean()
        if self.amount is None or self.amount <= MONEY_ZERO:
            raise ValidationError({"amount": "Capital transaction amount must be greater than zero."})

    @property
    def is_withdrawal(self):
        return self.transaction_type == "withdrawal"

    @property
    def is_owner_loan(self):
        return self.transaction_type == "owner_loan"

    @property
    def is_loan_repayment(self):
        return self.transaction_type == "loan_repayment"

    def __str__(self):
        return f"{self.get_transaction_type_display()} - Rs {self.amount}"



class EggPOSSaleAudit(models.Model):
    """Append-only snapshot of every privileged invoice correction."""
    ACTION_CHOICES = [("edit", "Edit"), ("reverse", "Reverse"), ("restore", "Restore")]
    sale = models.ForeignKey(EggPOSSale, on_delete=models.PROTECT, related_name="correction_history")
    admin = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="egg_pos_invoice_corrections")
    action = models.CharField(max_length=12, choices=ACTION_CHOICES)
    reason = models.CharField(max_length=255)
    before = models.JSONField(default=dict)
    after = models.JSONField(default=dict)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]


class EggPOSInventoryWriteOff(models.Model):
    """An auditable write-off of one physical FIFO lot, valued at its actual landed cost.

    Write-offs only reduce stock; they do not record sales or cash expenditure.
    A correction is made by a reversing journal, never by deleting this record.
    """

    REASONS = [
        ("breakage", "Breakage / damaged packaging"),
        ("spoilage", "Spoilage / quality failure"),
        ("expired", "Expired stock"),
        ("accident", "Unusual accident / loss"),
        ("other", "Other stock loss"),
    ]
    CLASSES = [
        ("routine", "Routine wastage (COGS)"),
        ("exceptional", "Exceptional loss (expense)"),
    ]
    submission_token = models.UUIDField(default=uuid4, unique=True, editable=False)
    lot = models.ForeignKey(EggPOSInventoryLot, on_delete=models.PROTECT, related_name="writeoffs")
    writeoff_date = models.DateField(default=timezone.localdate)
    quantity = models.PositiveIntegerField()
    unit_cost = models.DecimalField(max_digits=14, decimal_places=6)
    total_cost = models.DecimalField(max_digits=14, decimal_places=2)
    classification = models.CharField(max_length=15, choices=CLASSES, default="routine")
    reason = models.CharField(max_length=20, choices=REASONS, default="breakage")
    notes = models.TextField(blank=True)
    recorded_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="retail_stock_writeoffs")
    created_at = models.DateTimeField(auto_now_add=True)
    is_voided = models.BooleanField(default=False)
    voided_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="retail_stock_writeoffs_voided", null=True, blank=True)
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    @property
    def reference(self):
        return f"RNLOSS-{self.pk:06d}" if self.pk else "RNLOSS-NEW"

    def __str__(self):
        return f"{self.reference} - {self.lot.product.sku} - {self.quantity}"
