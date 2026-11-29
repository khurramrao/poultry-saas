"""Run: python manage.py test api.online_combined_cart_tests"""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from api.models.accounting import JournalEntry
from api.models.egg_pos import EggPOSInventoryLot, EggPOSProduct, EggPOSSale, EggPOSSupplier
from api.models.egg_pos_prebooking import EggPOSManualPrebooking, EggPOSManualPrebookingLine
from api.models.online_shop import OnlineOffer, OnlineOrder, OnlineDeliveryZone
from api.services.egg_pos_prebooking_whatsapp import build_prebooking_whatsapp


class CombinedOnlineCartTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.eggs = EggPOSProduct.objects.create(
            name='RayNoor Test Brown Eggs', sku='RNCMB-EGG-001',
            default_sale_price=Decimal('30.00'),
        )
        cls.ghee = EggPOSProduct.objects.create(
            name='RayNoor Test Cow Ghee 500g', sku='RNCMB-GHEE-001',
            category='ghee', weight_grams=Decimal('500.00'),
            default_sale_price=Decimal('1699.00'),
        )
        cls.egg_offer = OnlineOffer.objects.create(
            product=cls.eggs, pack_size=30, price_per_pack=Decimal('1200.00'),
            is_active=True, prebooking_enabled=True,
        )
        cls.ghee_offer = OnlineOffer.objects.create(
            product=cls.ghee, pack_size=1, price_per_pack=Decimal('1699.00'),
            is_active=True,
        )
        cls.supplier = EggPOSSupplier.objects.create(name='RayNoor Combined Test Supplier')
        cls.lot = EggPOSInventoryLot.objects.create(
            product=cls.ghee, supplier=cls.supplier, source_type='purchase',
            lot_code='RNCMB-GHEE-LOT-1', quantity_received=6,
            quantity_remaining=6, unit_cost=Decimal('1100.00'),
        )
        cls.zone = OnlineDeliveryZone.objects.create(
            name='Combined Lahore Test Area', delivery_fee=Decimal('350.00'),
            minimum_order=Decimal('1000.00'), is_active=True,
        )
        cls.admin = get_user_model().objects.create_superuser(
            username='combined_test_admin', email='combined@test.example', password='Test!23456789',
        )

    def add(self, offer, count=1):
        return self.client.post(reverse('raynoor_cart_update'), {
            'offer_id': offer.pk, 'count': count,
        })

    def mixed_cart(self):
        # In-stock ghee first, then unavailable eggs, one customer-facing cart.
        self.add(self.ghee_offer)
        self.add(self.egg_offer)

    def checkout_data(self):
        return {
            'name': 'RayNoor Lahore Customer',
            'phone': '03001234567',
            'zone_id': str(self.zone.pk),
            'address': 'House 12 Street 8 Johar Town Lahore',
            'expected_date': '',
            'note': 'Deliver both together',
        }

    def test_mixed_cart_creates_one_existing_pos_prebooking_and_zero_sales(self):
        self.mixed_cart()
        cart = self.client.get(reverse('raynoor_cart'))
        self.assertContains(cart, 'Combined Pre-Booking Summary')
        self.assertContains(cart, 'Awaiting stock')
        self.assertContains(cart, 'Available now')
        page = self.client.get(reverse('raynoor_checkout'))
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, 'Request One Combined Delivery')
        response = self.client.post(reverse('raynoor_checkout'), self.checkout_data())
        self.assertEqual(response.status_code, 302)
        booking = EggPOSManualPrebooking.objects.get()
        self.assertEqual(booking.channel, 'online')
        self.assertEqual(booking.status, 'awaiting_stock')
        self.assertIsNone(booking.created_by_id)
        self.assertEqual(booking.quoted_items_total, Decimal('2899.00'))
        self.assertEqual(booking.online_delivery_zone_id, self.zone.pk)
        self.assertEqual(booking.online_delivery_fee_quote, Decimal('350.00'))
        self.assertEqual(booking.online_delivery_address, self.checkout_data()['address'])
        self.assertEqual(booking.lines.count(), 2)
        self.assertEqual(set(booking.lines.values_list('unit', flat=True)), {'jar', 'tray'})
        self.assertEqual(set(booking.lines.values_list('online_offer_id', flat=True)),
                         {self.ghee_offer.pk, self.egg_offer.pk})
        self.assertEqual(booking.events.count(), 1)
        self.assertEqual(OnlineOrder.objects.count(), 0)
        self.assertEqual(EggPOSSale.objects.count(), 0)
        self.lot.refresh_from_db()
        self.assertEqual(self.lot.quantity_remaining, 6)
        self.assertEqual(JournalEntry.objects.count(), 0)
        receipt = self.client.get(response.url)
        self.assertEqual(receipt.status_code, 200)
        self.assertContains(receipt, booking.booking_number)
        self.assertContains(receipt, 'One delivery charge')
        self.assertIn('no-store', receipt.headers['Cache-Control'])
        msg = build_prebooking_whatsapp(booking)['message']
        self.assertIn('One Delivery Fee', msg)
        self.assertIn('Combined Quote', msg)
        self.assertIn('Available items will wait', msg)

    def test_live_offer_can_still_follow_normal_checkout(self):
        self.add(self.ghee_offer)
        response = self.client.post(reverse('raynoor_checkout'), self.checkout_data())
        self.assertEqual(response.status_code, 302)
        self.assertEqual(OnlineOrder.objects.count(), 1)
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 0)
        self.assertEqual(OnlineOrder.objects.get().delivery_fee, Decimal('350.00'))

    def test_prebooking_disabled_blocks_unavailable_pack(self):
        self.egg_offer.prebooking_enabled = False
        self.egg_offer.save(update_fields=['prebooking_enabled'])
        self.add(self.egg_offer)
        self.assertNotIn(str(self.egg_offer.pk), self.client.session.get('raynoor_cart', {}))
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 0)

    def test_zone_minimum_is_checked_server_side(self):
        self.mixed_cart()
        self.zone.minimum_order = Decimal('3500.00')
        self.zone.save(update_fields=['minimum_order'])
        response = self.client.post(reverse('raynoor_checkout'), self.checkout_data())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 0)

    def test_duplicate_post_cannot_create_second_booking(self):
        self.mixed_cart()
        page = self.client.get(reverse('raynoor_checkout'))
        self.assertEqual(page.status_code, 200)
        self.client.post(reverse('raynoor_checkout'), self.checkout_data())
        self.client.post(reverse('raynoor_checkout'), self.checkout_data())
        self.assertEqual(EggPOSManualPrebooking.objects.count(), 1)

    def test_checkout_source_does_not_allow_six_lines_for_five_row_staff_editor(self):
        # Use assess_cart directly with six prebooking-enabled SKU packs.
        from api.services.online_combined_cart import inspect_cart
        cart = {str(self.egg_offer.pk): 1, str(self.ghee_offer.pk): 1}
        for i in range(4):
            product = EggPOSProduct.objects.create(
                name=f'Extra unstocked {i}', sku=f'RNCMB-EXTRA-{i}',
                category='ghee', weight_grams=Decimal('500'),
                default_sale_price=Decimal('1200'),
            )
            offer = OnlineOffer.objects.create(
                product=product, pack_size=1, price_per_pack=Decimal('1200'),
                is_active=True, prebooking_enabled=True,
            )
            cart[str(offer.pk)] = 1
        _, _, mixed, error = inspect_cart(cart)
        self.assertTrue(mixed)
        self.assertIn('five', error)
