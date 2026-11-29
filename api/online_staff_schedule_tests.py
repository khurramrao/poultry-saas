"""Run after existing 0103/0104 migrations:
    python manage.py test api.online_staff_schedule_tests
"""
from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from api.models.egg_pos import EggPOSProduct, EggPOSSupplier, EggPOSInventoryLot
from api.models.egg_pos_prebooking import (
    EggPOSManualPrebooking, EggPOSManualPrebookingEvent,
    EggPOSManualPrebookingLine,
)
from api.models.online_shop import OnlineDeliveryZone, OnlineOffer, OnlineOrder
from api.services.egg_pos_prebooking_whatsapp import build_prebooking_whatsapp


class StaffControlledWebsiteScheduleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.eggs = EggPOSProduct.objects.create(
            name='RayNoor Schedule Test Eggs', sku='RNSCHEDULE-EGG-01',
            default_sale_price=Decimal('35.00'),
        )
        cls.ghee = EggPOSProduct.objects.create(
            name='RayNoor Schedule Test Ghee', sku='RNSCHEDULE-GHEE-01',
            category='ghee', weight_grams=Decimal('500'),
            default_sale_price=Decimal('1699.00'),
        )
        cls.eggs_offer = OnlineOffer.objects.create(
            product=cls.eggs, pack_size=30, price_per_pack=Decimal('1200.00'),
            is_active=True, prebooking_enabled=True,
        )
        cls.ghee_offer = OnlineOffer.objects.create(
            product=cls.ghee, pack_size=1, price_per_pack=Decimal('1699.00'),
            is_active=True,
        )
        supplier = EggPOSSupplier.objects.create(name='Schedule test supplier')
        cls.lot = EggPOSInventoryLot.objects.create(
            product=cls.ghee, supplier=supplier, source_type='purchase',
            lot_code='RNSCHEDULE-GHEE-01', quantity_received=5,
            quantity_remaining=5, unit_cost=Decimal('1000.00'),
        )
        cls.zone = OnlineDeliveryZone.objects.create(
            name='Schedule Test Lahore', delivery_fee=Decimal('300.00'),
            minimum_order=Decimal('1000.00'), is_active=True,
        )
        cls.admin = get_user_model().objects.create_superuser(
            username='schedule_test_admin', email='schedule@test.example',
            password='TEST-Strong-123456',
        )
        cls.register = reverse('egg_pos_manual_prebookings')

    def booking_from_website(self):
        booking = EggPOSManualPrebooking.objects.create(
            customer_name='Customer Website', customer_phone='03001234567',
            delivery_area=self.zone.name, channel='online',
            online_delivery_zone=self.zone, online_delivery_fee_quote=Decimal('300.00'),
            online_delivery_address='House 7, DHA Lahore',
            expected_date=None, status='awaiting_stock', created_by=None,
        )
        EggPOSManualPrebookingLine.objects.create(
            booking=booking, product=self.eggs, online_offer=self.eggs_offer,
            quantity=1, unit='tray', quoted_unit_price=Decimal('1200.00'),
        )
        EggPOSManualPrebookingLine.objects.create(
            booking=booking, product=self.ghee, online_offer=self.ghee_offer,
            quantity=1, unit='jar', quoted_unit_price=Decimal('1699.00'),
        )
        return booking

    def schedule_data(self, booking, **overrides):
        data = {
            'action': 'schedule_delivery', 'booking_id': str(booking.pk),
            'expected_date': (timezone.localdate() + timedelta(days=2)).isoformat(),
            'delivery_time_from': '14:00', 'delivery_time_to': '18:00',
            'customer_contacted': 'yes',
        }
        data.update(overrides)
        return data

    def test_website_request_has_prominent_source_and_no_whatsapp_before_schedule(self):
        booking = self.booking_from_website()
        self.client.force_login(self.admin)
        response = self.client.get(self.register, {'source': 'online'})
        self.assertContains(response, 'Booked via RayNoor Website')
        self.assertContains(response, 'Awaiting staff schedule')
        self.assertContains(response, 'Set Delivery Schedule After Customer Call')
        self.assertNotContains(response, 'Send Pre-Booking Details')
        self.assertEqual(response.context['source_filter'], 'online')
        self.assertIsNone(booking.expected_date)

    def test_only_staff_with_customer_call_can_save_audited_schedule(self):
        booking = self.booking_from_website()
        self.client.force_login(self.admin)
        denied = self.client.post(self.register, self.schedule_data(booking, customer_contacted=''))
        self.assertEqual(denied.status_code, 302)
        booking.refresh_from_db()
        self.assertIsNone(booking.expected_date)
        saved = self.client.post(self.register, self.schedule_data(booking))
        self.assertEqual(saved.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.expected_date, timezone.localdate() + timedelta(days=2))
        self.assertEqual(booking.delivery_time_from.strftime('%H:%M'), '14:00')
        self.assertEqual(booking.delivery_time_to.strftime('%H:%M'), '18:00')
        self.assertEqual(booking.status, 'awaiting_stock')
        self.assertTrue(EggPOSManualPrebookingEvent.objects.filter(booking=booking, action='scheduled').exists())
        self.assertEqual(self.lot.quantity_remaining, 5)
        self.assertEqual(OnlineOrder.objects.count(), 0)
        page = self.client.get(self.register)
        self.assertContains(page, 'Send Pre-Booking Details')
        draft = build_prebooking_whatsapp(booking)['message']
        self.assertIn('Agreed Delivery Date', draft)
        self.assertIn('Agreed Delivery Window', draft)
        self.assertIn('not yet confirmed', draft)

    def test_no_online_reconfirmation_without_schedule(self):
        booking = self.booking_from_website()
        self.client.force_login(self.admin)
        self.client.post(self.register, {'action': 'stock_arrived', 'booking_id': str(booking.pk)})
        denied = self.client.post(self.register, {
            'action': 'reconfirmed', 'booking_id': str(booking.pk),
            'reconfirmation_channel': 'phone', 'customer_said_yes': 'yes',
        })
        self.assertEqual(denied.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'contact_customer')
        self.client.post(self.register, self.schedule_data(booking))
        self.client.post(self.register, {
            'action': 'reconfirmed', 'booking_id': str(booking.pk),
            'reconfirmation_channel': 'phone', 'customer_said_yes': 'yes',
        })
        booking.refresh_from_db()
        self.assertEqual(booking.status, 'confirmed')
        self.assertIn('Send Booking Confirmation',
                      [build_prebooking_whatsapp(booking)['label']])

    def test_normal_edit_cannot_change_website_source_or_override_call_agreed_schedule(self):
        booking = self.booking_from_website()
        self.client.force_login(self.admin)
        self.client.post(self.register, self.schedule_data(booking))
        response = self.client.post(self.register, {
            'action': 'update', 'booking_id': str(booking.pk),
            'channel': 'tiktok', 'customer_name': booking.customer_name,
            'customer_phone': booking.customer_phone,
            'delivery_area': booking.delivery_area,
            'expected_date': '', 'delivery_time_from': '', 'delivery_time_to': '',
            'product_1': str(self.eggs.pk), 'quantity_1': '1',
            'unit_1': 'tray', 'quoted_unit_price_1': '1200.00',
            'product_2': str(self.ghee.pk), 'quantity_2': '1',
            'unit_2': 'jar', 'quoted_unit_price_2': '1699.00',
            'notes': 'Please call at gate.',
        })
        self.assertEqual(response.status_code, 302)
        booking.refresh_from_db()
        self.assertEqual(booking.channel, 'online')
        self.assertIsNotNone(booking.expected_date)
        self.assertEqual(set(booking.lines.values_list('online_offer_id', flat=True)),
                         {self.eggs_offer.pk, self.ghee_offer.pk})

    def test_public_combined_form_has_no_date_field_and_ignores_spoofed_date(self):
        self.client.post(reverse('raynoor_cart_update'), {'offer_id': self.ghee_offer.pk, 'count': 1})
        self.client.post(reverse('raynoor_cart_update'), {'offer_id': self.eggs_offer.pk, 'count': 1})
        page = self.client.get(reverse('raynoor_checkout'))
        self.assertEqual(page.status_code, 200)
        self.assertNotContains(page, 'name="expected_date"')
        response = self.client.post(reverse('raynoor_checkout'), {
            'name': 'Customer Website', 'phone': '03001234567',
            'zone_id': str(self.zone.pk),
            'address': 'House 9 Street 7, Lahore',
            'expected_date': (timezone.localdate() + timedelta(days=5)).isoformat(),
            'note': 'Phone to confirm please',
        })
        self.assertEqual(response.status_code, 302)
        booking = EggPOSManualPrebooking.objects.get()
        self.assertIsNone(booking.expected_date)
        self.assertEqual(booking.channel, 'online')

    def test_public_single_prebooking_ignores_spoofed_date(self):
        url = reverse('raynoor_online_prebooking', kwargs={'offer_id': self.eggs_offer.pk})
        page = self.client.get(url)
        self.assertNotContains(page, 'name="expected_date"')
        response = self.client.post(url, {
            'request_token': page.context['form']['request_token'],
            'customer_name': 'Customer Website', 'customer_phone': '03007654321',
            'delivery_area': 'Lahore', 'quantity': '1',
            'expected_date': (timezone.localdate() + timedelta(days=6)).isoformat(),
            'notes': 'Please call',
        })
        self.assertEqual(response.status_code, 302)
        self.assertIsNone(EggPOSManualPrebooking.objects.get().expected_date)
