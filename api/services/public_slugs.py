"""Stable public offer URLs. Old slugs stay assigned to the same offer."""
import re
from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils.text import slugify

MAX_SLUG = 120
SLUG_PATTERN = r'[a-z0-9]+(?:-[a-z0-9]+)*'

def validate_public_slug(value):
    if (not value or len(value) > MAX_SLUG or not re.search('[a-z]', value)
            or not re.fullmatch(SLUG_PATTERN, value)):
        raise ValidationError('Use up to 120 lowercase letters, numbers and single hyphens; include a letter.')
    return value

def suggest_slug(offer):
    raw = slugify(offer.title or offer.product.name).replace('_', '-')
    raw = re.sub(r'^raynoor(?:-organic-farms)?-', '', raw)
    raw = re.sub(r'(?<=\d)-(?=(?:gm|g|kg)(?:-|$))', '', raw)
    raw = raw.replace('premium-raw-sidr-beri-honey', 'sidr-honey')
    raw = raw.replace('sidr-beri-honey', 'sidr-honey')
    raw = re.sub(r'-+', '-', raw).strip('-')
    if offer.product.category == 'egg' and not re.search(rf'(?:^|-){offer.pack_size}(?:-|$)', raw):
        raw = f'{raw}-{offer.pack_size}-pack'
    elif offer.product.category != 'egg' and offer.product.weight_grams and not re.search(r'(?:^|-)\d+(?:g|gm|kg)(?:-|$)', raw):
        grams = offer.product.weight_grams
        grams_text = format(grams, 'f')
        if '.' in grams_text:
            grams_text = grams_text.rstrip('0').rstrip('.')
        size = f'{int(grams / 1000)}kg' if grams >= 1000 and grams % 1000 == 0 else f'{grams_text}g'
        raw = f'{raw}-{slugify(size.replace(".", "-"))}'
    raw = raw.strip('-')
    if not raw or not re.search('[a-z]', raw):
        raw = f'product-{offer.pk}'
    return raw[:MAX_SLUG].rstrip('-')

def available_slug(offer, using=None):
    from api.models.public_offer_urls import OnlineOfferSlug
    return OnlineOfferSlug.objects.using(using or offer._state.db or 'default')

def canonical_slug(offer_id, using='default'):
    from api.models.public_offer_urls import OnlineOfferSlug
    return OnlineOfferSlug.objects.using(using).filter(
        offer_id=offer_id, is_current=True).values_list('slug', flat=True).first()

def ensure_offer_slug(offer, using=None):
    """Assign an automatic slug once. Naming/title changes never alter it."""
    from api.models.online_shop import OnlineOffer
    using = using or offer._state.db or 'default'
    with transaction.atomic(using=using):
        OnlineOffer.objects.using(using).select_for_update().only('pk').get(pk=offer.pk)
        qs = available_slug(offer, using)
        existing = qs.filter(offer=offer, is_current=True).first()
        if existing:
            return existing.slug
        base = suggest_slug(offer)
        i = 1
        while True:
            suffix = '' if i == 1 else f'-{i}'
            candidate = base[:MAX_SLUG-len(suffix)].rstrip('-') + suffix
            try:
                with transaction.atomic(using=using):
                    qs.create(offer=offer, slug=candidate, is_current=True)
                return candidate
            except IntegrityError:
                # A concurrent offer may have claimed the same human-readable name.
                if not qs.filter(slug=candidate).exists():
                    raise
                i += 1

def set_offer_slug(offer, requested):
    """Change canonical URL while retaining all previous names for permanent redirects."""
    from api.models.online_shop import OnlineOffer
    requested = validate_public_slug(requested)
    using = offer._state.db or 'default'
    with transaction.atomic(using=using):
        OnlineOffer.objects.using(using).select_for_update().only('pk').get(pk=offer.pk)
        qs = available_slug(offer, using)
        target = qs.filter(slug=requested).first()
        if target and target.offer_id != offer.pk:
            raise ValidationError('This URL is already assigned to another product (including historical URLs).')
        if target and target.is_current:
            return requested
        if target:
            raise ValidationError('A historical URL cannot be made current again because it may have a cached permanent redirect. Choose a new URL.')
        qs.filter(offer=offer, is_current=True).update(is_current=False)
        try:
            with transaction.atomic(using=using):
                qs.create(offer=offer, slug=requested, is_current=True)
        except IntegrityError as exc:
            raise ValidationError('This product URL is no longer available. Choose another.') from exc
        return requested
