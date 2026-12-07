"""Customer invoice sharing, with the existing staff access and COD rules."""
from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase
from django.urls import reverse
from api.models.egg_pos import EggPOSCustomer, EggPOSProduct, EggPOSSale, EggPOSSaleItem, EggPOSSalePayment, EggPOSUserAccess
from api.models.online_shop import OnlineOrder, OnlineDeliveryZone
from api.services.invoice_sharing import invoice_data, normalize_whatsapp_phone


class WhatsAppPhoneTests(SimpleTestCase):
    def test_phone_normalization(self):
        for value in ('0300-1234567', '3001234567', '+92 300 1234567', '923001234567', '0092 3001234567'):
            self.assertEqual(normalize_whatsapp_phone(value), '923001234567')
        self.assertEqual(normalize_whatsapp_phone('+44 7700 900123'), '447700900123')
        for value in ('', '0300', '03123456789 ext 5', '03001234567 / 03111234567', '04212345678'):
            self.assertEqual(normalize_whatsapp_phone(value), '')


class InvoiceSharingTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.staff = users.objects.create_user('share-staff', password='test-password')
        cls.other = users.objects.create_user('share-other', password='test-password')
        cls.admin = users.objects.create_superuser('share-admin', 'share@example.test', 'test-password')
        for user in (cls.staff, cls.other):
            EggPOSUserAccess.objects.create(user=user, can_sell=True, can_manage=False)
        cls.customer = EggPOSCustomer.objects.create(name='Saved name', phone='03111234567')
        cls.sale = EggPOSSale.objects.create(sale_number='RNE-SHARE-TEST', customer=cls.customer, customer_name='Invoice Customer', customer_phone='0300-1234567', subtotal=Decimal('1250'), discount_amount=Decimal('50'), net_total=Decimal('1200'), created_by=cls.staff)
        product = EggPOSProduct.objects.create(name='Sidr Honey 250g', sku='SHARE-HONEY', category='honey')
        EggPOSSaleItem.objects.create(sale=cls.sale, product=product, quantity=1, sale_unit='jar', unit_count=1, unit_size=1, unit_price=Decimal('1250'), unit_rate=Decimal('1250'), line_total=Decimal('1250'))

    def url(self):
        return reverse('egg_pos_sale_invoice', kwargs={'sale_id': self.sale.pk})

    def test_message_uses_snapshot_and_partial_payment(self):
        EggPOSSalePayment.objects.create(sale=self.sale, amount=Decimal('500'), recorded_by=self.staff)
        share = invoice_data(EggPOSSale.objects.get(pk=self.sale.pk))
        self.assertEqual(share['number'], '923001234567')
        self.assertEqual(dict(share['summary'])['Balance payable'], 'Rs 700.00')
        self.assertEqual(parse_qs(urlsplit(share['message_url']).query)['text'][0], share['message'])
        self.assertIn('Sidr Honey 250g', share['message'])
        self.client.force_login(self.staff)
        page = self.client.get(self.url())
        self.assertContains(page, 'Share Invoice on WhatsApp')
        self.assertContains(page, 'Print Parcel Label')
        self.assertContains(page, 'Download PDF')
        self.assertContains(page, 'https://wa.me/923001234567?')
        self.assertIn('no-store', page['Cache-Control'])

    def test_pdf_access_and_no_mutation(self):
        self.client.force_login(self.staff)
        response = self.client.get(self.url() + '?format=pdf')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response['Content-Type'], 'application/pdf')
        self.assertIn('RNE-SHARE-TEST.pdf', response['Content-Disposition'])
        self.assertIn('no-store', response['Cache-Control'])
        self.assertTrue(b''.join(response.streaming_content).startswith(b'%PDF-'))
        self.assertFalse(self.sale.payments.exists())
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.url() + '?format=pdf').status_code, 302)
        self.client.logout()
        self.assertEqual(self.client.get(self.url() + '?format=pdf').status_code, 302)

    def test_reversed_invoice_cannot_share_or_download(self):
        EggPOSSale.objects.filter(pk=self.sale.pk).update(is_reversed=True)
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(self.url()), 'WhatsApp Invoice')
        self.assertEqual(self.client.get(self.url() + '?format=pdf').status_code, 403)

    def test_delivered_cod_is_not_second_payment_request(self):
        zone = OnlineDeliveryZone.objects.create(name='Share zone', delivery_fee=Decimal('100'), is_active=True)
        OnlineOrder.objects.create(order_number='RNWEB-SHARE-TEST', customer_name='Invoice Customer', customer_phone='03001234567', address='Lahore', zone=zone, status=OnlineOrder.DELIVERED, subtotal=Decimal('1250'), promo_discount=Decimal('150'), delivery_fee=Decimal('100'), total=Decimal('1200'), pos_sale=self.sale)
        data = invoice_data(EggPOSSale.objects.get(pk=self.sale.pk))
        self.assertNotIn('Balance payable', data['message'])
        self.assertIn('not a request for an additional payment', data['message'])
        self.assertIn('Delivery charge', data['message'])

    def test_fully_paid_and_missing_phone(self):
        EggPOSSalePayment.objects.create(sale=self.sale, amount=Decimal('1200'), recorded_by=self.staff)
        EggPOSSale.objects.filter(pk=self.sale.pk).update(customer=None, customer_phone='')
        share = invoice_data(EggPOSSale.objects.get(pk=self.sale.pk))
        self.assertEqual(share['message_url'], '')
        self.assertEqual(dict(share['summary'])['Balance payable'], 'Rs 0.00')
        self.assertIn('Paid in full', share['note'])
