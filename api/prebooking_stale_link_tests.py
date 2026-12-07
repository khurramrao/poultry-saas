"""Regression coverage for stale and invalid pre-booking conversion links."""
from django.contrib.auth import get_user_model
from django.contrib.messages import get_messages
from django.test import TestCase
from django.urls import reverse
from api.models.egg_pos import EggPOSProduct, EggPOSSale
from api.models.egg_pos_prebooking import EggPOSManualPrebooking as Booking, EggPOSManualPrebookingLine as Line


class PrebookingStaleLinkTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('staleadmin', 'stale@example.com', 'x-12345')
        self.client.force_login(self.admin)
        self.product = EggPOSProduct.objects.create(name='White Eggs', sku='STALE-001')
        self.url = reverse('egg_pos_new_sale')
        self.register = reverse('egg_pos_manual_prebookings')

    def booking(self, status, reference=''):
        booking = Booking.objects.create(created_by=self.admin, customer_name='Test Customer', customer_phone='03001234567', channel='tiktok', status=status, invoice_reference=reference)
        Line.objects.create(booking=booking, product=self.product, quantity=1, unit='tray')
        return booking

    def check_redirect(self, raw_id, expected):
        response = self.client.get(self.url, {'prebooking': raw_id})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(self.register + '?status=all'))
        self.assertIn(expected, ' '.join(str(m) for m in get_messages(response.wsgi_request)))
        self.assertEqual(EggPOSSale.objects.count(), 0)

    def test_completed_booking(self):
        self.check_redirect(self.booking('completed', 'RNE-00999').pk, 'RNE-00999')

    def test_cancelled_booking(self):
        self.check_redirect(self.booking('cancelled').pk, 'cancelled')

    def test_awaiting_confirmation(self):
        self.check_redirect(self.booking('contact_customer').pk, 'Reconfirm')

    def test_missing_booking(self):
        self.check_redirect(999999, 'was not found')

    def test_invalid_booking(self):
        self.check_redirect('abc', 'Invalid pre-booking reference')

    def test_confirmed_booking_still_opens_sale_draft(self):
        booking = self.booking('confirmed')
        response = self.client.get(self.url, {'prebooking': booking.pk})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context['prebooking_prefill']['id'], booking.pk)
        self.assertEqual(EggPOSSale.objects.count(), 0)

    def test_confirmed_but_linked_booking_is_blocked(self):
        self.check_redirect(self.booking('confirmed', 'RNE-00999').pk, 'RNE-00999')

    def test_stale_post_does_not_show_unlinked_sale_form(self):
        booking = self.booking('completed', 'RNE-00999')
        response = self.client.post(self.url, {'prebooking_id': booking.pk})
        self.assertEqual(response.status_code, 302)
        self.assertTrue(response.url.startswith(self.register + '?status=all'))
        self.assertEqual(EggPOSSale.objects.count(), 0)
