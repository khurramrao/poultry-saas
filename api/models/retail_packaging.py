"""RayNoor material stocks and audited conversion into finished retail inventory.

A capped jar is ONE input item; never model its cap as another consumption item.
Ingredient units use grams/millilitres, while packaging uses individual pieces.
"""
import uuid
from decimal import Decimal

from django.conf import settings
from django.db import models
from django.utils import timezone


class RetailInputMaterial(models.Model):
    PACKAGING = 'packaging'
    INGREDIENT = 'ingredient'
    KIND_CHOICES = [(PACKAGING, 'Packaging'), (INGREDIENT, 'Bulk ingredient')]
    # Container includes its cap. Printed pouches count as containers; labels are separate.
    CONTAINER = 'container'
    LABEL = 'label'
    PACKAGING_ROLE_CHOICES = [(CONTAINER, 'Jar / Pouch (cap included)'), (LABEL, 'Label / Sticker')]
    UNIT_CHOICES = [('each', 'Pieces / sets'), ('g', 'Grams'), ('ml', 'Millilitres')]

    code = models.CharField(max_length=45, unique=True)
    name = models.CharField(max_length=160)
    kind = models.CharField(max_length=16, choices=KIND_CHOICES)
    packaging_role = models.CharField(
        max_length=16, choices=PACKAGING_ROLE_CHOICES, default=CONTAINER,
        help_text='Used only for packaging. One complete jar includes its cap.',
    )
    unit = models.CharField(max_length=8, choices=UNIT_CHOICES)
    low_stock_at = models.DecimalField(max_digits=15, decimal_places=3, default=Decimal('0'))
    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('kind', 'name', 'id')

    def __str__(self):
        return f'{self.code} · {self.name}'


class RetailInputLot(models.Model):
    """One immutable receipt (with its own FIFO cost), not a P&L expense."""
    METHOD_CHOICES = [
        ('payable', 'Supplier payable (not yet paid)'),
        ('cash', 'Paid from Main Cash'),
        ('bank', 'Paid by Bank / Digital'),
    ]

    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    material = models.ForeignKey(RetailInputMaterial, on_delete=models.PROTECT, related_name='lots')
    supplier = models.ForeignKey('api.EggPOSSupplier', on_delete=models.PROTECT, related_name='material_receipts')
    received_date = models.DateField(default=timezone.localdate)
    expiry_date = models.DateField(null=True, blank=True)
    quantity_received = models.DecimalField(max_digits=15, decimal_places=3)
    quantity_remaining = models.DecimalField(max_digits=15, decimal_places=3)
    unit_cost = models.DecimalField(max_digits=15, decimal_places=6)
    total_cost = models.DecimalField(max_digits=16, decimal_places=2)
    payment_method = models.CharField(max_length=10, choices=METHOD_CHOICES, default='payable')
    reference = models.CharField(max_length=120, blank=True)
    notes = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='retail_material_receipts')
    created_at = models.DateTimeField(auto_now_add=True)

    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='reversed_material_receipts')
    reversal_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ('received_date', 'id')

    def __str__(self):
        return f'{self.material.code} / {self.quantity_remaining} {self.material.unit}'


class RetailPackingRecipe(models.Model):
    """One formula per final retail SKU. It must contain packaging AND bulk content."""
    product = models.OneToOneField('api.EggPOSProduct', on_delete=models.PROTECT, related_name='retail_packing_recipe')
    primary_packaging_material = models.ForeignKey(
        RetailInputMaterial, on_delete=models.PROTECT, blank=True, null=True,
        related_name='primary_container_recipes',
        help_text='One shared jar-with-cap or pouch inventory SKU; selected on the product master.',
    )
    primary_label_material = models.ForeignKey(
        RetailInputMaterial, on_delete=models.PROTECT, blank=True, null=True,
        related_name='primary_label_recipes',
        help_text='One shared label/sticker SKU per finished unit, if required.',
    )
    is_active = models.BooleanField(default=True)
    notes = models.CharField(max_length=255, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('product__name',)

    def __str__(self):
        return f'Packing recipe · {self.product.sku}'


class RetailPackingRecipeLine(models.Model):
    recipe = models.ForeignKey(RetailPackingRecipe, on_delete=models.CASCADE, related_name='lines')
    material = models.ForeignKey(RetailInputMaterial, on_delete=models.PROTECT, related_name='recipe_uses')
    qty_per_unit = models.DecimalField(max_digits=15, decimal_places=3)

    class Meta:
        constraints = [models.UniqueConstraint(fields=('recipe', 'material'), name='rn_unique_recipe_input')]
        ordering = ('material__kind', 'id')


class RetailPackingRun(models.Model):
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    recipe = models.ForeignKey(RetailPackingRecipe, on_delete=models.PROTECT, related_name='packing_runs')
    product = models.ForeignKey('api.EggPOSProduct', on_delete=models.PROTECT, related_name='packing_runs')
    packed_date = models.DateField(default=timezone.localdate)
    quantity = models.PositiveIntegerField()
    total_cost = models.DecimalField(max_digits=16, decimal_places=2)
    unit_cost = models.DecimalField(max_digits=15, decimal_places=6)
    finished_lot = models.OneToOneField('api.EggPOSInventoryLot', on_delete=models.PROTECT, related_name='packing_run')
    material_usage = models.JSONField(default=list, blank=True)
    notes = models.CharField(max_length=500, blank=True)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='retail_packing_runs')
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-packed_date', '-id')


class RetailPackingConsumption(models.Model):
    run = models.ForeignKey(RetailPackingRun, on_delete=models.PROTECT, related_name='consumptions')
    source_lot = models.ForeignKey(RetailInputLot, on_delete=models.PROTECT, related_name='packing_consumptions')
    quantity_used = models.DecimalField(max_digits=15, decimal_places=3)
    cost = models.DecimalField(max_digits=16, decimal_places=2)

    class Meta:
        ordering = ('source_lot__material_id', 'source_lot_id')


class RetailStockUsage(models.Model):
    PURPOSE_CHOICES = [
        ('sampling', 'Customer sampling'), ('promotion', 'Influencer / promotional sampling'),
        ('quality', 'Quality testing'), ('development', 'Product development / consumed trials'),
        ('damage', 'Damaged stock / abnormal loss'), ('expired', 'Expired stock'),
        ('internal', 'Business internal consumption'), ('drawings', 'Owner personal consumption'),
        ('sadaqah', 'Sadaqah (business)'),
        ('donation', 'Charitable Donation (business)'),
        ('zakat', 'Zakat (business-borne)'),
        ('personal_sadaqah', 'Sadaqah (owner drawings)'),
        ('personal_donation', 'Charitable Donation (owner drawings)'),
        ('personal_zakat', 'Zakat (owner drawings)'),
    ]
    token = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    material = models.ForeignKey(RetailInputMaterial, on_delete=models.PROTECT, null=True, blank=True, related_name='stock_usages')
    product = models.ForeignKey('api.EggPOSProduct', on_delete=models.PROTECT, null=True, blank=True, related_name='stock_usages')
    usage_date = models.DateField(default=timezone.localdate)
    purpose = models.CharField(max_length=20, choices=PURPOSE_CHOICES)
    quantity = models.DecimalField(max_digits=15, decimal_places=3)
    unit = models.CharField(max_length=8)
    total_cost = models.DecimalField(max_digits=16, decimal_places=2)
    debit_code = models.CharField(max_length=12)
    credit_code = models.CharField(max_length=12)
    notes = models.CharField(max_length=500)
    created_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name='retail_stock_usages')
    created_at = models.DateTimeField(auto_now_add=True)
    reversed_at = models.DateTimeField(null=True, blank=True)
    reversed_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT, null=True, blank=True, related_name='reversed_retail_stock_usages')
    reversal_reason = models.CharField(max_length=500, blank=True)

    class Meta:
        ordering = ('-usage_date', '-id')
        constraints = [models.CheckConstraint(condition=(models.Q(material__isnull=False, product__isnull=True) | models.Q(material__isnull=True, product__isnull=False)), name='rn_usage_one_stock_type')]


class RetailStockUsageAllocation(models.Model):
    usage = models.ForeignKey(RetailStockUsage, on_delete=models.PROTECT, related_name='allocations')
    material_lot = models.ForeignKey(RetailInputLot, on_delete=models.PROTECT, null=True, blank=True, related_name='stock_usage_allocations')
    finished_lot = models.ForeignKey('api.EggPOSInventoryLot', on_delete=models.PROTECT, null=True, blank=True, related_name='stock_usage_allocations')
    quantity = models.DecimalField(max_digits=15, decimal_places=3)
    cost = models.DecimalField(max_digits=16, decimal_places=2)

    class Meta:
        constraints = [models.CheckConstraint(condition=(models.Q(material_lot__isnull=False, finished_lot__isnull=True) | models.Q(material_lot__isnull=True, finished_lot__isnull=False)), name='rn_usage_allocation_one_lot')]
