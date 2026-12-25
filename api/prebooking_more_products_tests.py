"""Manual pre-booking regression tests for variable-length product lists."""
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from api.models.egg_pos import EggPOSProduct, EggPOSSale
from api.models.egg_pos_prebooking import EggPOSManualPrebooking as Booking
from api.services.egg_pos_prebooking_sale import prefill_for_sale
from api.services.egg_pos_prebooking_whatsapp import build_prebooking_whatsapp
from api.views.egg_pos_prebookings import MAX_BOOKING_LINES


class MoreProductsTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser('booking-tester', password='test-only-pass')
        cls.specs = [
            ('Organic Egg', 'egg', 'pack6', 3, '290'),
            ('Buffalo Desi Ghee 500gm', 'ghee', 'jar', 1, '1849'),
            ('Cow Desi Ghee 500gm', 'ghee', 'jar', 1, '1699'),
            ('Garlic & Herb Butter 250g', 'butter', 'jar', 1, '899'),
            ('Unsalted Butter 250g', 'butter', 'jar', 1, '630'),
            ('Turmeric', 'spices', 'jar', 1, '349'),
            ('Chilli flakes', 'spices', 'jar', 1, '249'),
            ('Chilli powder', 'spices', 'jar', 1, '349'),
            ('Sidr honey', 'honey', 'jar', 1, '1250'),
        ]
        cls.products = [EggPOSProduct.objects.create(name=row[0], category=row[1], sku=f'PB-ROW-{i}')
                        for i, row in enumerate(cls.specs, 1)]
        cls.url = reverse('egg_pos_manual_prebookings')

    def setUp(self):
        self.client.force_login(self.owner)

    def payload(self, count=9):
        data = dict(action='create', request_token=str(uuid4()), customer_name='Test Buyer',
                    customer_phone='03001234567', channel='whatsapp')
        for i in range(1, count+1):
            pos = (i - 1) % len(self.products)
            _, _, unit, qty, price = self.specs[pos]
            data.update({f'product_{i}': str(self.products[pos].pk), f'quantity_{i}': str(qty),
                         f'unit_{i}': unit, f'quoted_unit_price_{i}': price})
        return data

    def test_new_form_and_nine_item_quote(self):
        response = self.client.get(self.url)
        self.assertEqual(len(response.context['line_rows']), 1)
        self.assertContains(response, '+ Add another product')
        self.assertContains(response, 'pb-remove')
        payload = self.payload()
        self.assertEqual(self.client.post(self.url, payload).status_code, 302)
        self.assertEqual(self.client.post(self.url, payload).status_code, 302)
        booking = Booking.objects.get()
        self.assertEqual(booking.lines.count(), 9)
        self.assertEqual(booking.lines.first().eggs_count, 18)
        self.assertEqual(sum(line.quoted_line_total for line in booking.lines.all()[:5]), Decimal('5947.00'))
        self.assertEqual(booking.quoted_items_total, Decimal('8144.00'))
        text = build_prebooking_whatsapp(booking)['message']
        self.assertEqual(text.count('▪ *'), 9)
        self.assertIn('*Quoted Total: Rs 8,144*', text)
        self.assertIn('Sidr honey', text)
        self.assertContains(self.client.get(self.url), 'class="pb-saved-item"', count=9)
        booking.status = 'confirmed'
        booking.save(update_fields=['status'])
        items = prefill_for_sale(self.owner, booking.pk, [])['items']
        self.assertEqual(len(items), 9)
        self.assertEqual(items[0]['eggs'], 18)
        self.assertFalse(EggPOSSale.objects.exists())

    def test_extend_existing_five_then_edit_ninth(self):
        self.client.post(self.url, self.payload(5))
        booking = Booking.objects.get()
        self.assertEqual(booking.quoted_items_total, Decimal('5947.00'))
        data = self.payload()
        data.update(action='update', booking_id=str(booking.pk))
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        form = self.client.get(self.url, {'edit': booking.pk})
        self.assertContains(form, 'name="quantity_9"')
        self.assertEqual(len(form.context['line_rows']), 9)
        data.update(quantity_9='2')
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertEqual(Booking.objects.get().quoted_items_total, Decimal('9394.00'))
        self.assertEqual(booking.lines.count(), 9)

    def test_invalid_last_item_preserves_the_form_and_prior_booking(self):
        self.client.post(self.url, self.payload(5))
        booking = Booking.objects.get()
        data = self.payload()
        data.update(action='update', booking_id=str(booking.pk), quantity_9='')
        response = self.client.post(self.url, data)
        self.assertContains(response, 'quantity in item 9')
        self.assertContains(response, 'name="quoted_unit_price_9"')
        self.assertEqual(response.context['line_rows'][8]['quoted_unit_price'], '1250')
        self.assertEqual(booking.lines.count(), 5)
        self.assertEqual(booking.quoted_items_total, Decimal('5947.00'))

    def test_skipped_row_keeps_later_items(self):
        data = self.payload()
        for key in ('product_6', 'quantity_6', 'unit_6', 'quoted_unit_price_6'):
            data.pop(key)
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        booking = Booking.objects.get()
        self.assertEqual(booking.lines.count(), 8)
        self.assertEqual(booking.lines.last().product_id, self.products[-1].pk)
        self.assertEqual(booking.quoted_items_total, Decimal('7795.00'))

    def test_late_missing_rate_does_not_finalize_partial_total(self):
        data = self.payload()
        data['quoted_unit_price_9'] = ''
        self.assertEqual(self.client.post(self.url, data).status_code, 302)
        self.assertIsNone(Booking.objects.get().quoted_items_total)

    def test_limit_is_explicit_and_never_saves_partial_data(self):
        self.assertContains(self.client.post(self.url, self.payload(MAX_BOOKING_LINES+1)),
                            f'Up to {MAX_BOOKING_LINES} product rows')
        self.assertFalse(Booking.objects.exists())
        self.assertEqual(self.client.post(self.url, self.payload(MAX_BOOKING_LINES)).status_code, 302)
        self.assertEqual(Booking.objects.get().lines.count(), MAX_BOOKING_LINES)

    def test_duplicate_field_rejected(self):
        data = self.payload()
        data['quantity_7'] = ['1', '2']
        self.assertContains(self.client.post(self.url, data), 'submitted twice')
        self.assertFalse(Booking.objects.exists())
