"""Public product names live separately from the stock and checkout models."""
from django.db import models
from django.db.models.signals import post_save
from django.dispatch import receiver
from .online_shop import OnlineOffer


class OnlineOfferSlug(models.Model):
    """Global registry of current and historical public product slugs."""
    offer = models.ForeignKey(OnlineOffer, on_delete=models.CASCADE, related_name='public_slugs')
    slug = models.SlugField(max_length=120, unique=True)
    is_current = models.BooleanField(default=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=['offer'], condition=models.Q(is_current=True),
                                    name='rn_one_current_offer_slug'),
        ]


@receiver(post_save, sender=OnlineOffer, dispatch_uid='raynoor.assign_public_offer_slug')
def assign_offer_slug(sender, instance, created, raw, using, **kwargs):
    if created and not raw:
        from api.services.public_slugs import ensure_offer_slug
        ensure_offer_slug(instance, using=using)
