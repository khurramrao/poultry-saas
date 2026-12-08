import json
import os
from decimal import Decimal
from datetime import timedelta
from django.utils import timezone
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from api.models.egg_pos import EggPOSProduct, EggPOSInventoryLot, EggPOSSupplier
from api.models.online_shop import OnlineOffer, OnlineDeliveryZone, OnlineOrder, OnlinePromotion


@patch.dict(os.environ, {'RAYNOOR_META_PIXEL_ID': '1573218591308415'})
class MetaPixelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        product = EggPOSProduct.objects.create(name='Pixel test eggs', sku='META-EGGS', default_sale_price=Decimal('20'))
        supplier = EggPOSSupplier.objects.create(name='Pixel supplier')
        EggPOSInventoryLot.objects.create(product=product, supplier=supplier, source_type='purchase', lot_code='META-LOT', quantity_received=300, quantity_remaining=300, unit_cost=Decimal('14'))
        cls.offer = OnlineOffer.objects.create(product=product, pack_size=12, price_per_pack=Decimal('500'), is_active=True)
        cls.zone = OnlineDeliveryZone.objects.create(name='Pixel Lahore', delivery_fee=Decimal('100'), minimum_order=Decimal('100'), is_active=True)
        cls.staff = get_user_model().objects.create_user(username='pixel-staff', is_staff=True)

    def add(self):
        return self.client.post(reverse('raynoor_cart_update'), {'offer_id': self.offer.pk, 'count': 2})

    def checkout(self):
        return self.client.post(reverse('raynoor_checkout'), {'name':'Private Buyer','phone':'03001234567','address':'Private Street Lahore','zone_id':self.zone.pk})

    def test_disabled_and_staff(self):
        self.assertContains(self.client.get(reverse('raynoor_store')), '1573218591308415')
        with patch.dict(os.environ, {'RAYNOOR_META_PIXEL_ID':''}):
            self.assertNotContains(self.client.get(reverse('raynoor_store')), 'rn-meta-config')
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(reverse('raynoor_store')), 'rn-meta-config')

    def test_marketing_independent_of_google_and_cart_once(self):
        self.client.cookies['rn_marketing_consent']='yes'
        self.add()
        self.assertNotIn('rn_cart_event',self.client.session)
        self.assertEqual(self.client.session['rn_meta_cart_event']['quantity'],2)
        self.assertContains(self.client.get(reverse('raynoor_cart')), '"item_id": "META-EGGS"')
        self.assertNotIn('rn_meta_cart_event', self.client.session)
        self.assertNotContains(self.client.get(reverse('raynoor_checkout')), 'rn-meta-config')

    def test_no_consent_preserves_checkout(self):
        self.add()
        self.assertNotIn('rn_meta_cart_event',self.client.session)
        response=self.checkout()
        order=OnlineOrder.objects.get()
        self.assertRedirects(response,reverse('raynoor_order_tracking',kwargs={'token':order.token}),fetch_redirect_response=False)

    def test_receipt_one_time_and_private_tracking(self):
        self.client.cookies['rn_marketing_consent']='yes'
        self.add(); response=self.checkout()
        order=OnlineOrder.objects.get()
        receipt=reverse('raynoor_meta_receipt')
        self.assertRedirects(response,receipt,fetch_redirect_response=False)
        page=self.client.get(receipt)
        self.assertContains(page,'"value": 1000.0')
        self.assertContains(page,'META-EGGS')
        for private in (order.token,order.customer_name,order.customer_phone,order.address):
            self.assertNotContains(page,private)
        self.assertContains(self.client.get(receipt),'<script id="rn-meta-purchase" type="application/json">null</script>',html=True)
        self.assertRedirects(self.client.get(receipt+'?continue=1'),reverse('raynoor_order_tracking',kwargs={'token':order.token}),fetch_redirect_response=False)
        self.assertNotContains(self.client.get(reverse('raynoor_order_tracking',kwargs={'token':order.token})), 'rn-meta-config')
        self.assertRedirects(self.client.get(receipt),reverse('raynoor_store'),fetch_redirect_response=False)

    def test_combined_consent_only_once_and_private_pages_excluded(self):
        for url in (reverse('home'), reverse('raynoor_store'), reverse('raynoor_product_detail', args=[self.offer.pk])):
            page=self.client.get(url)
            self.assertContains(page, 'id="rn-cookie-banner"', count=1)
            self.assertContains(page, 'id="rn-cookie-settings"', count=1)
            self.assertNotContains(page, 'id="rn-marketing-choice"')
            self.assertNotContains(page, 'id="rn-analytics-choice"')
        self.client.force_login(self.staff)
        self.assertNotContains(self.client.get(reverse('raynoor_store')), 'id="rn-cookie-banner"')

    def test_meta_checkout_uses_flash_discounted_product_value(self):
        sale=OnlinePromotion.objects.create(code='METATEST15', is_flash=True, discount_type='percent', discount_value=15, ends_at=timezone.now()+timedelta(hours=1), per_customer_limit=None)
        sale.products.add(self.offer.product)
        self.add()
        page=self.client.get(reverse('raynoor_cart'))
        self.assertContains(page, 'id="rn-meta-checkout" data-value="850.00"')
        self.assertEqual(page.context['subtotal'], Decimal('1000.00'))
