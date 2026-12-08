"""Lahore retail web orders. Separate from Django staff and Egg POS wholesale customers."""
import secrets
from decimal import Decimal
from django.conf import settings
from django.db import models
from django.core.validators import MinValueValidator
from django.utils import timezone


def tracking_secret():
    return secrets.token_urlsafe(24)


class OnlineRetailAccount(models.Model):
    name = models.CharField(max_length=120)
    phone = models.CharField(max_length=15, unique=True, null=True, blank=True)
    email = models.EmailField(blank=True)
    password_hash = models.CharField(max_length=255)
    verified_email = models.EmailField(null=True, blank=True, unique=True)
    google_subject = models.CharField(max_length=255, null=True, blank=True, unique=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.phone or self.verified_email or self.email or f"Customer {self.pk}"


class OnlineSavedAddress(models.Model):
    account = models.ForeignKey(OnlineRetailAccount, on_delete=models.CASCADE, related_name='addresses')
    label = models.CharField(max_length=40)
    address = models.CharField(max_length=500)
    zone = models.ForeignKey('api.OnlineDeliveryZone', on_delete=models.PROTECT)


class OnlineInvoiceAccess(models.Model):
    # Explicit administrator-approved historical invoice; never match by phone alone.
    account = models.ForeignKey(OnlineRetailAccount, on_delete=models.CASCADE, related_name='invoice_access')
    sale = models.OneToOneField('api.EggPOSSale', on_delete=models.CASCADE)
    approved_by = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.PROTECT)
    approved_at = models.DateTimeField(auto_now_add=True)


class OnlineOffer(models.Model):
    product = models.ForeignKey('api.EggPOSProduct', on_delete=models.PROTECT, related_name='online_offers')
    pack_size = models.PositiveSmallIntegerField(choices=[(1, '1 jar'), (6, '6 eggs'), (12, '12 eggs'), (30, '30 eggs')])
    price_per_pack = models.DecimalField(max_digits=12, decimal_places=2, validators=[MinValueValidator(Decimal('0.01'))])
    title = models.CharField(max_length=160, blank=True)
    is_active = models.BooleanField(default=False)
    meta_catalogue_enabled = models.BooleanField(default=False, help_text='Include this eligible non-egg listing in the public Meta product feed.')
    prebooking_enabled = models.BooleanField(
        default=False,
        help_text='Allow a customer to request this pack when fewer than one full pack is available.',
    )
    sort_order = models.PositiveSmallIntegerField(default=0)
    # Small optimized JPEG stored in PostgreSQL: persists across Railway deployments.
    # Do not store product photos in the ephemeral container filesystem.
    photo_data = models.BinaryField(null=True, blank=True, editable=False)
    photo_mime = models.CharField(max_length=30, blank=True, default='', editable=False)
    photo_updated_at = models.DateTimeField(null=True, blank=True, editable=False)
    photo_fit = models.CharField(max_length=8, choices=[('contain', 'Show full photo'), ('cover', 'Fill frame (crop edges)')], default='contain')
    photo_position = models.CharField(max_length=6, choices=[('center', 'Center'), ('top', 'Top'), ('bottom', 'Bottom'), ('left', 'Left'), ('right', 'Right')], default='center')
    photo_alt = models.CharField(max_length=180, blank=True, default='', help_text='Descriptive image alt text for accessibility and search engines; plain text only.')
    description = models.TextField(blank=True, default='', help_text='Customer-facing pack details. Plain text; line breaks are supported.')
    seo_title = models.CharField(max_length=70, blank=True, default='', help_text='Optional browser/search result title, max 70 characters.')
    seo_description = models.CharField(max_length=160, blank=True, default='', help_text='Optional search result summary, max 160 characters.')
    egg_weight_label = models.CharField(max_length=80, blank=True, default='', help_text='Optional actual egg weight, e.g. 55–60 g per egg.')

    @property
    def has_photo(self):
        return bool(self.photo_mime)


    class Meta:
        ordering = ('sort_order', 'id')
        constraints = [models.UniqueConstraint(fields=['product', 'pack_size'], name='unique_online_egg_pack')]

    @property
    def pack_label(self):
        if self.product.category == 'egg':
            return f'{self.pack_size} eggs'
        return self.product.retail_quantity_label(self.pack_size)

    def __str__(self):
        return self.title or f'{self.product.name} · {self.pack_label}'


class OnlineOfferGalleryPhoto(models.Model):
    """Up to four supplementary pack images, compressed and stored in PostgreSQL."""
    offer = models.ForeignKey(OnlineOffer, on_delete=models.CASCADE, related_name='gallery_photos')
    photo_data = models.BinaryField(editable=False)
    photo_mime = models.CharField(max_length=30, default='image/jpeg', editable=False)
    alt_text = models.CharField(max_length=180, blank=True)
    sort_order = models.PositiveSmallIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('sort_order', 'id')

    def __str__(self):
        return f'{self.offer} – gallery image {self.pk}'


class OnlineDeliveryZone(models.Model):
    name = models.CharField(max_length=100, unique=True)
    delivery_fee = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal('0'))])
    minimum_order = models.DecimalField(max_digits=10, decimal_places=2, default=Decimal('0'), validators=[MinValueValidator(Decimal('0'))])
    own_rider_allowed = models.BooleanField(default=True)
    third_party_allowed = models.BooleanField(default=True)
    is_active = models.BooleanField(default=False)

    class Meta:
        ordering = ('name',)

    def __str__(self):
        return self.name


class OnlinePromotion(models.Model):
    is_flash = models.BooleanField(default=False, verbose_name="Public flash sale (automatic)")
    show_on_home = models.BooleanField(default=True, help_text="Show a homepage banner for an active flash sale.")
    flash_pack_limit = models.PositiveIntegerField(null=True, blank=True, help_text="Maximum discounted packs across the campaign; blank means unlimited.")
    code = models.CharField(max_length=40, unique=True)
    discount_type = models.CharField(max_length=10, choices=[('percent','Percentage'),('fixed','Fixed rupees')])
    discount_value = models.DecimalField(max_digits=12, decimal_places=2)
    starts_at = models.DateTimeField(default=timezone.now)
    ends_at = models.DateTimeField()
    is_active = models.BooleanField(default=True)
    minimum_subtotal = models.DecimalField(max_digits=12, decimal_places=2, default=0)
    maximum_discount = models.DecimalField(max_digits=12, decimal_places=2, null=True, blank=True)
    per_customer_limit = models.PositiveIntegerField(null=True, blank=True, default=1, help_text='Blank means unlimited.')
    customer_limit_period = models.CharField(max_length=10, choices=[('campaign','Entire campaign'),('daily','Calendar day'),('weekly','Calendar week (Monday–Sunday)'),('monthly','Calendar month')], default='campaign')
    total_limit = models.PositiveIntegerField(null=True, blank=True, help_text='Blank means unlimited.')
    budget = models.DecimalField(max_digits=14, decimal_places=2, null=True, blank=True)
    categories = models.ManyToManyField('api.RetailProductCategory', blank=True)
    products = models.ManyToManyField('api.EggPOSProduct', blank=True)
    eligibility = models.CharField(max_length=12, choices=[('all','All customers'),('new','First delivered order'),('returning','Returning customers'),('selected','Selected phones')], default='all')
    allowed_phones = models.TextField(blank=True, help_text='Comma-separated Pakistani mobile numbers; used for selected customers.')

    def __str__(self):
        return self.code

    def clean(self):
        import re
        from django.core.exceptions import ValidationError
        self.code = self.code.strip().upper()
        if not re.fullmatch(r'[A-Z0-9_-]{3,40}', self.code):
            raise ValidationError({'code':'Use 3–40 letters, digits, hyphens or underscores.'})
        if self.starts_at and self.ends_at and self.ends_at <= self.starts_at:
            raise ValidationError({'ends_at':'Expiry must follow the start.'})
        if self.discount_value is not None and (self.discount_value <= 0 or (self.discount_type == 'percent' and self.discount_value > 100)):
            raise ValidationError({'discount_value':'Enter a positive discount; percentages cannot exceed 100.'})
        for field in ('maximum_discount','budget','per_customer_limit','total_limit'):
            value = getattr(self,field)
            if value is not None and value <= 0:
                raise ValidationError({field:'Enter a positive amount or leave blank.'})
        if self.minimum_subtotal is not None and self.minimum_subtotal < 0:
            raise ValidationError({'minimum_subtotal':'Cannot be negative.'})
        if self.is_flash and (self.discount_type != 'percent' or self.eligibility != 'all'):
            raise ValidationError('Public flash sales must use a percentage discount and be open to all customers.')
        if self.flash_pack_limit is not None and self.flash_pack_limit <= 0:
            raise ValidationError({'flash_pack_limit': 'Enter a positive pack limit or leave blank.'})
        if self.eligibility == 'selected':
            from api.services.online_promotions import normalize_phone
            try:
                phones = [normalize_phone(x) for x in self.allowed_phones.split(',') if x.strip()]
            except ValueError as exc:
                raise ValidationError({'allowed_phones':str(exc)})
            if not phones:
                raise ValidationError({'allowed_phones':'Enter at least one phone.'})
            self.allowed_phones = ','.join(sorted(set(phones)))


class OnlineOrder(models.Model):
    RESERVED = 'reserved'
    CONFIRMED = 'confirmed'
    PACKED = 'packed'
    DISPATCHED = 'dispatched'
    DELIVERED = 'delivered'
    CANCELLED = 'cancelled'
    EXPIRED = 'expired'
    STATUS_CHOICES = [
        (RESERVED, 'Awaiting confirmation'), (CONFIRMED, 'Confirmed'),
        (PACKED, 'Packed'), (DISPATCHED, 'Out for delivery'),
        (DELIVERED, 'Delivered'), (CANCELLED, 'Cancelled'), (EXPIRED, 'Expired'),
    ]
    account = models.ForeignKey(OnlineRetailAccount, null=True, blank=True, on_delete=models.SET_NULL, related_name='orders')
    token = models.CharField(max_length=64, unique=True, default=tracking_secret, editable=False)
    order_number = models.CharField(max_length=30, unique=True, null=True, blank=True)
    customer_name = models.CharField(max_length=120)
    customer_phone = models.CharField(max_length=15)
    address = models.TextField()
    zone = models.ForeignKey(OnlineDeliveryZone, on_delete=models.PROTECT)
    note = models.CharField(max_length=500, blank=True)
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=RESERVED)
    reserved_until = models.DateTimeField(null=True, blank=True)
    subtotal = models.DecimalField(max_digits=14, decimal_places=2)
    promotion = models.ForeignKey(OnlinePromotion, null=True, blank=True, on_delete=models.PROTECT, related_name="orders")
    promo_code = models.CharField(max_length=40, blank=True)
    flash_packs = models.PositiveIntegerField(default=0, help_text="Snapshot of packs discounted by the public flash sale.")
    marketing_source = models.CharField(max_length=24, blank=True, default="")
    marketing_campaign = models.CharField(max_length=64, blank=True, default="")
    promo_discount = models.DecimalField(max_digits=14, decimal_places=2, default=Decimal("0.00"))
    delivery_fee = models.DecimalField(max_digits=12, decimal_places=2)
    total = models.DecimalField(max_digits=14, decimal_places=2)
    delivery_method = models.CharField(max_length=20, choices=[('own','Own rider'),('third','Third party')], blank=True)
    rider_name = models.CharField(max_length=120, blank=True)
    tracking_reference = models.CharField(max_length=120, blank=True)
    delivery_cost = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal('0'))
    pos_sale = models.OneToOneField('api.EggPOSSale', null=True, blank=True, on_delete=models.PROTECT, related_name='online_order')
    cod_settled_at = models.DateTimeField(null=True, blank=True)
    cancelled_reason = models.CharField(max_length=255, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ('-created_at', '-id')
        indexes = [models.Index(fields=['status', 'reserved_until'])]

    @property
    def is_reserving(self):
        return self.status in (self.CONFIRMED, self.PACKED, self.DISPATCHED) or (
            self.status == self.RESERVED and self.reserved_until and self.reserved_until > timezone.now()
        )

    def __str__(self):
        return self.order_number or f'Online #{self.pk or "new"}'


class OnlineOrderItem(models.Model):
    order = models.ForeignKey(OnlineOrder, on_delete=models.CASCADE, related_name='items')
    offer = models.ForeignKey(OnlineOffer, on_delete=models.PROTECT)
    product = models.ForeignKey('api.EggPOSProduct', on_delete=models.PROTECT)
    product_name = models.CharField(max_length=160)
    pack_size = models.PositiveSmallIntegerField()
    pack_count = models.PositiveSmallIntegerField()
    egg_quantity = models.PositiveIntegerField()
    pack_price = models.DecimalField(max_digits=12, decimal_places=2)
    line_total = models.DecimalField(max_digits=14, decimal_places=2)

    @property
    def pack_label(self):
        return self.product.retail_quantity_label(self.pack_size)

    class Meta:
        ordering = ('id',)

class OnlineOrderItemSource(models.Model):
    """Physical SKU mix selected at packing, before the final POS invoice.

    These reservations do not change inventory remaining until delivery; they
    protect the chosen source SKU while the order is packed/dispatched.
    """
    item = models.ForeignKey(OnlineOrderItem, on_delete=models.CASCADE, related_name='source_allocations')
    source_product = models.ForeignKey('api.EggPOSProduct', on_delete=models.PROTECT)
    quantity = models.PositiveIntegerField(validators=[MinValueValidator(1)])

    class Meta:
        constraints = [models.UniqueConstraint(
            fields=['item', 'source_product'], name='unique_online_item_source_sku',
        )]


class OnlineOrderEvent(models.Model):
    """Immutable history for admin actions, independent of POS invoice audit."""
    order = models.ForeignKey(OnlineOrder, on_delete=models.CASCADE, related_name='events')
    actor = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.SET_NULL, null=True, blank=True)
    event = models.CharField(max_length=40)
    previous_status = models.CharField(max_length=20, blank=True)
    new_status = models.CharField(max_length=20)
    details = models.CharField(max_length=500, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-created_at','-id')


class OnlineRetailPasswordReset(models.Model):
    """Customer recovery requests; tokens are never saved in plaintext."""
    PENDING = 'pending'
    ISSUED = 'issued'
    USED = 'used'
    REVOKED = 'revoked'
    STATUS_CHOICES = [
        (PENDING, 'Awaiting verification'),
        (ISSUED, 'Reset link sent'),
        (USED, 'Password reset completed'),
        (REVOKED, 'Revoked'),
    ]
    account = models.ForeignKey(OnlineRetailAccount, on_delete=models.CASCADE, related_name='password_reset_requests')
    status = models.CharField(max_length=12, choices=STATUS_CHOICES, default=PENDING)
    token_hash = models.CharField(max_length=64, blank=True, default='')
    created_at = models.DateTimeField(auto_now_add=True)
    issued_at = models.DateTimeField(null=True, blank=True)
    expires_at = models.DateTimeField(null=True, blank=True)
    used_at = models.DateTimeField(null=True, blank=True)
    verified_by = models.ForeignKey(settings.AUTH_USER_MODEL, null=True, blank=True, on_delete=models.SET_NULL)

    class Meta:
        ordering = ('-created_at', '-pk')
        indexes = [models.Index(fields=['account', 'status'], name='retail_reset_acct_status_idx')]


class OnlineMarketingLink(models.Model):
    name = models.CharField(max_length=100)
    source = models.CharField(max_length=24)
    campaign = models.CharField(max_length=64, blank=True)
    content = models.CharField(max_length=64, blank=True)
    offer = models.ForeignKey(OnlineOffer, null=True, blank=True, on_delete=models.PROTECT)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ('-id',)


class OnlineTrafficDaily(models.Model):
    day = models.DateField()
    event = models.CharField(max_length=16)
    source = models.CharField(max_length=24)
    offer_key = models.PositiveBigIntegerField(default=0)
    count = models.PositiveBigIntegerField(default=0)

    class Meta:
        constraints = [models.UniqueConstraint(fields=['day', 'event', 'source', 'offer_key'], name='rn_traffic_daily_unique')]
