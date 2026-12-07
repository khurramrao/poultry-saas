from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from django.contrib.auth import get_user_model
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from api.models.egg_pos import EggPOSSale, EggPOSUserAccess
from api.models.customer_invoice_link import CustomerInvoiceLink


@override_settings(RAYNOOR_PUBLIC_INVOICES_ENABLED=True, DEBUG=False)
class CustomerInvoiceLinkTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.staff = get_user_model().objects.create_user('link-staff', password='test-password')
        cls.other = get_user_model().objects.create_user('link-other', password='test-password')
        for user in (cls.staff, cls.other):
            EggPOSUserAccess.objects.create(user=user, can_sell=True, can_manage=False)
        cls.sale = EggPOSSale.objects.create(sale_number='RNE-LINK-TEST', customer_name='Test Customer', customer_phone='03001234567', subtotal=Decimal('2400'), net_total=Decimal('2400'), created_by=cls.staff)

    def invoice_url(self):
        return reverse('egg_pos_sale_invoice', kwargs={'sale_id': self.sale.pk})

    def issue(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.invoice_url(), {'customer_link_action': 'share'})
        self.assertEqual(response.status_code, 302)
        message = parse_qs(urlsplit(response['Location']).query)['text'][0]
        url = message.splitlines()[-1]
        self.assertTrue(url.startswith('https://raynoororganics.com/invoice/view/'))
        self.assertNotIn('Discount:', message)
        self.assertNotIn('https://raynoororganics.com\n', message)
        self.assertIn('View / download your invoice (PDF)', message)
        self.assertIn('Payment summary', message)
        self.assertNotEqual(CustomerInvoiceLink.objects.get(sale=self.sale).token_digest, url.rstrip('/').split('/')[-1])
        self.client.logout()
        return urlsplit(url).path

    def test_public_page_pdf_and_rotation(self):
        first = self.issue()
        response = self.client.get(first)
        self.assertContains(response, 'RNE-LINK-TEST')
        self.assertNotContains(response, '03001234567')
        self.assertNotContains(response, 'googletagmanager')
        self.assertIn('no-store', response['Cache-Control'])
        self.assertIn('noindex', response['X-Robots-Tag'])
        pdf = self.client.get(first + '?format=pdf')
        self.assertEqual(pdf.status_code, 200)
        self.assertTrue(b''.join(pdf.streaming_content).startswith(b'%PDF-'))
        second = self.issue()
        self.assertEqual(self.client.get(first).status_code, 404)
        self.assertEqual(self.client.get(second).status_code, 200)

    def test_expiry_and_revoke(self):
        path = self.issue()
        CustomerInvoiceLink.objects.update(expires_at=timezone.now())
        self.assertEqual(self.client.get(path).status_code, 404)
        path = self.issue()
        self.client.force_login(self.staff)
        self.client.post(self.invoice_url(), {'customer_link_action': 'revoke'})
        self.client.logout()
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_ownership_and_recipient_change(self):
        self.client.force_login(self.other)
        self.client.post(self.invoice_url(), {'customer_link_action': 'share'})
        self.assertFalse(CustomerInvoiceLink.objects.exists())
        path = self.issue()
        EggPOSSale.objects.filter(pk=self.sale.pk).update(customer_phone='03111234567')
        self.assertEqual(self.client.get(path).status_code, 404)

    def test_reversed_invoice(self):
        path = self.issue()
        EggPOSSale.objects.filter(pk=self.sale.pk).update(is_reversed=True)
        self.assertEqual(self.client.get(path).status_code, 404)

    @override_settings(RAYNOOR_PUBLIC_INVOICES_ENABLED=False)
    def test_disabled(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.invoice_url(), {'customer_link_action': 'share'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(CustomerInvoiceLink.objects.exists())

    @override_settings(DEBUG=True)
    def test_debug_blocks_existing_public_link(self):
        self.client.force_login(self.staff)
        response = self.client.post(self.invoice_url(), {'customer_link_action': 'share'})
        self.assertEqual(response.status_code, 403)
        self.assertFalse(CustomerInvoiceLink.objects.exists())
