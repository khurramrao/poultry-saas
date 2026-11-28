"""Run: python manage.py test api.online_prebooking_tests"""
from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse

from api.models.egg_pos import EggPOSInventoryLot, EggPOSProduct, EggPOSSupplier
from api.models.egg_pos_prebooking import (
    EggPOSManualPrebooking, EggPOSManualPrebookingEvent, EggPOSManualPrebookingLine,
)
from api.models.online_shop import OnlineOffer, OnlineOrder, OnlineOrderItem


class OnlinePrebookingFlowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.product = EggPOSProduct.objects.create(
            name='RayNoor Desi Eggs Test', sku='WEB-PREBOOK-ORG', default_sale_price=Decimal('35'),
        )
        cls.offer = OnlineOffer.objects.create(
            product=cls.product, pack_size=30, price_per_pack=Decimal('1200.00'),
            title='Desi Eggs Tray of 30', is_active=True, prebooking_enabled=True,
        )
        cls.supplier = EggPOSSupplier.objects.create(name='Online pre-booking supplier')
        cls.staff = get_user_model().objects.create_superuser(
            username='online_prebook_owner', email='owner@example.test', password='Strong987654321',
        )

    def url(self):
        return reverse('raynoor_online_prebooking', kwargs={'offer_id': self.offer.pk})

    def valid_data(self, **changes):
        page = self.client.get(self.url())
        token = page.context['form']['request_token']
        params = {
            'customer_name': 'Customer Test',
            'customer_phone': '03001234567',
            'delivery_area': 'Johar Town Lahore',
            'quantity': '2',
            'expected_date': '',
            'notes': 'Please contact before dispatch',
            'request_token': token,
            'website': '',
        }
        params.update(changes)
        return params

    def test_out_of_stock_card_links_to_prebooking_only_when_enabled(self):
        response = self.client.get(reverse('raynoor_store'))
        self.assertContains(response, 'Pre-Book Now')
        self.assertContains(response, self.url())
        self.offer.prebooking_enabled = False
        self.offer.save(update_fields=['prebooking_enabled'])
        response = self.client.get(reverse('raynoor_store'))
        self.assertNotContains(response, self.url())
        self.assertContains(response, 'Currently Unavailable')
        self.assertEqual(self.client.get(self.url()).status_code, 404)

    def test_out_of_stock_prebooking_creates_only_requested_lines_and_audit(self):
        data = self.valid_data()
        response = self.client.post(self.url(), data)
        self.assertRedirects(response, reverse('raynoor_store'))
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 1)
        booking = EggPOSManualPrebooking.objects.get()
        self.assertEqual(booking.channel, 'online')
        self.assertEqual(booking.status, 'awaiting_stock')
        self.assertIsNone(booking.created_by_id)
        self.assertEqual(booking.customer_phone, '03001234567')
        line = booking.lines.get()
        self.assertEqual(line.product_id, self.product.pk)
        self.assertEqual(line.quantity, 2)
        self.assertEqual(line.unit, 'tray')
        self.assertEqual(line.eggs_count, 60)
        self.assertEqual(line.quoted_unit_price, Decimal('1200.00'))
        self.assertEqual(EggPOSManualPrebookingEvent.objects.filter(booking=booking).count(), 1)
        self.assertEqual(OnlineOrder.objects.count(), 0)
        self.assertEqual(OnlineOrderItem.objects.count(), 0)
        self.assertEqual(EggPOSInventoryLot.objects.count(), 0)
        self.client.force_login(self.staff)
        register = self.client.get(reverse('egg_pos_manual_prebookings'))
        self.assertContains(register, 'Customer Test')
        self.assertContains(register, 'Online Store')

    def test_repeated_token_does_not_create_multiple_requests(self):
        data = self.valid_data()
        self.client.post(self.url(), data)
        self.client.post(self.url(), data)
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 1)
        self.assertEqual(EggPOSManualPrebookingLine.objects.count(), 1)

    def test_invalid_phone_and_oversized_quantity_are_rejected(self):
        self.assertEqual(self.client.post(self.url(), self.valid_data(customer_phone='abc')).status_code, 400)
        self.assertEqual(self.client.post(self.url(), self.valid_data(quantity='25')).status_code, 400)
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 0)

    def test_honeypot_and_repeat_phone_guard(self):
        self.assertEqual(self.client.post(self.url(), self.valid_data(website='spam')).status_code, 400)
        self.client.post(self.url(), self.valid_data())
        self.assertEqual(self.client.post(self.url(), self.valid_data()).status_code, 400)
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 1)

    def test_stock_arrived_before_post_rejects_prebooking(self):
        data = self.valid_data()
        EggPOSInventoryLot.objects.create(
            product=self.product, supplier=self.supplier, source_type='purchase',
            lot_code='WEB-PRE-001', quantity_received=30, quantity_remaining=30,
            unit_cost=Decimal('25'),
        )
        response = self.client.post(self.url(), data)
        self.assertRedirects(response, reverse('raynoor_product_detail', kwargs={'offer_id': self.offer.pk}))
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 0)

    def test_offer_toggle_restricts_requests_even_with_direct_url(self):
        data = self.valid_data()
        self.offer.prebooking_enabled = False
        self.offer.save(update_fields=['prebooking_enabled'])
        self.assertEqual(self.client.post(self.url(), data).status_code, 404)
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 0)

    def test_ghee_uses_jar_units(self):
        jar = EggPOSProduct.objects.create(
            name='Buffalo Desi Ghee 500g Test', sku='WEB-PRE-GB500', category='ghee',
            default_sale_price=Decimal('1800'), weight_grams=Decimal('500'),
        )
        offer = OnlineOffer.objects.create(
            product=jar, pack_size=1, price_per_pack=Decimal('1849'),
            is_active=True, prebooking_enabled=True,
        )
        url = reverse('raynoor_online_prebooking', kwargs={'offer_id': offer.pk})
        page = self.client.get(url)
        data = self.valid_data(customer_phone='03007654321')
        data['request_token'] = page.context['form']['request_token']
        r = self.client.post(url, data)
        self.assertEqual(r.status_code, 302)
        self.assertEqual(EggPOSManualPrebookingLine.objects.get().unit, 'jar')
        self.assertEqual(EggPOSManualPrebookingLine.objects.get().jars_count, 2)
