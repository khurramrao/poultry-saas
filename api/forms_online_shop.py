"""Owner-only forms for public egg pack and Lahore delivery setup."""
from django import forms
from django.db import transaction
from django.utils import timezone
from api.services.online_offer_images import prepare_offer_photo
from api.models.online_shop import OnlineOffer, OnlineDeliveryZone
from api.models.public_offer_urls import OnlineOfferSlug
from api.services.public_slugs import canonical_slug, validate_public_slug, set_offer_slug
from api.models.egg_pos import EggPOSProduct


class OnlineOfferSetupForm(forms.ModelForm):
    public_slug = forms.CharField(required=False, max_length=120, label='Product URL')
    photo_upload = forms.FileField(required=False, label='Upload product photo (JPG / PNG / WebP)')
    remove_photo = forms.BooleanField(required=False, label='Remove current photo')

    class Meta:
        model = OnlineOffer
        fields = ('product', 'pack_size', 'title', 'description', 'seo_title', 'seo_description', 'egg_weight_label', 'price_per_pack', 'photo_fit', 'photo_position', 'photo_alt', 'sort_order', 'is_active', 'prebooking_enabled')
        if hasattr(OnlineOffer, 'meta_catalogue_enabled'):
            fields += ('meta_catalogue_enabled',)
        labels = {
            'meta_catalogue_enabled': 'Include in Meta catalogue',
            'product': 'Existing RayNoor POS product', 'pack_size': 'Retail pack size',
            'title': 'Retail pack title (optional)', 'description': 'Product description (formatted)',
            'seo_title': 'SEO title (optional)', 'seo_description': 'Meta description (optional)',
            'egg_weight_label': 'Egg weight per piece (optional)',
            'price_per_pack': 'Retail price per pack (Rs)',
            'photo_fit': 'Photo display', 'photo_position': 'Photo alignment',
            'photo_alt': 'Image description (HTML alt text / SEO)',
            'sort_order': 'Display order', 'is_active': 'Show pack in online shop',
            'prebooking_enabled': 'Allow pre-booking when out of stock',
        }
        widgets = {
            'price_per_pack': forms.NumberInput(attrs={'min': '0.01', 'step': '0.01'}),
            'sort_order': forms.NumberInput(attrs={'min': '0'}),
        }

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance.pk:
            self.initial['public_slug'] = canonical_slug(self.instance.pk) or ''
        self.fields['product'].queryset = EggPOSProduct.objects.all().order_by('name')
        # Accept older admin/API forms that do not post the new optional image controls.
        self.fields['photo_fit'].required = False
        self.fields['photo_position'].required = False

    def clean_public_slug(self):
        raw = self.cleaned_data.get('public_slug', '').strip().lower()
        if not raw:
            return ''
        validate_public_slug(raw)
        if OnlineOfferSlug.objects.filter(slug=raw).exclude(offer_id=self.instance.pk).exists():
            raise forms.ValidationError('This URL is already assigned to another product (including historical URLs).')
        if OnlineOfferSlug.objects.filter(slug=raw, is_current=False).exists():
            raise forms.ValidationError('This address previously redirected to another URL. Choose a new URL.')
        return raw

    def clean_photo_fit(self):
        return self.cleaned_data.get('photo_fit') or 'contain'

    def clean_photo_position(self):
        return self.cleaned_data.get('photo_position') or 'center'

    def clean_photo_upload(self):
        file = self.cleaned_data.get('photo_upload')
        if file is None:
            return None
        return prepare_offer_photo(file)

    def save(self, commit=True):
        offer = super().save(commit=False)
        photo = self.cleaned_data.get('photo_upload')
        if photo:
            offer.photo_data = photo
            offer.photo_mime = 'image/jpeg'
            offer.photo_updated_at = timezone.now()
        elif self.cleaned_data.get('remove_photo'):
            offer.photo_data = None
            offer.photo_mime = ''
            offer.photo_updated_at = timezone.now()
        if commit:
            with transaction.atomic():
                offer.save()
                requested = self.cleaned_data.get('public_slug')
                if requested:
                    set_offer_slug(offer, requested)
                self.save_m2m()
        return offer

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('photo_upload') and cleaned.get('remove_photo'):
            self.add_error('remove_photo', 'Choose either a replacement photo or removal, not both.')
        product = cleaned.get('product')
        if cleaned.get('meta_catalogue_enabled') and product and product.is_egg:
            self.add_error('meta_catalogue_enabled', 'Egg listings are excluded from the Meta catalogue. They can still be sold on the website.')
        if product and cleaned.get('pack_size'):
            size = int(cleaned['pack_size'])
            if product.is_egg and size not in (6, 12, 30):
                self.add_error('pack_size', 'Egg offers must contain 6, 12 or 30 eggs.')
            if not product.is_egg and size != 1:
                self.add_error('pack_size', 'Non-egg offers sell one finished retail unit per pack.')
        if cleaned.get('is_active') and product is not None and not product.is_active:
            self.add_error('product', 'Activate this product in Retail POS before publishing the pack.')
        return cleaned


class OnlineDeliveryZoneSetupForm(forms.ModelForm):
    class Meta:
        model = OnlineDeliveryZone
        fields = ('name', 'delivery_fee', 'minimum_order', 'own_rider_allowed', 'third_party_allowed', 'is_active')
        labels = {
            'name': 'Lahore area', 'delivery_fee': 'Customer delivery charge (Rs)',
            'minimum_order': 'Minimum egg order subtotal (Rs)',
            'own_rider_allowed': 'Own rider available',
            'third_party_allowed': 'Third-party rider available',
            'is_active': 'Allow checkout in this area',
        }
        widgets = {
            'delivery_fee': forms.NumberInput(attrs={'min': '0', 'step': '0.01'}),
            'minimum_order': forms.NumberInput(attrs={'min': '0', 'step': '0.01'}),
        }

    def clean(self):
        cleaned = super().clean()
        if cleaned.get('is_active') and not (cleaned.get('own_rider_allowed') or cleaned.get('third_party_allowed')):
            self.add_error('is_active', 'Choose at least one delivery method before activating this area.')
        return cleaned
