from decimal import Decimal
from urllib.parse import parse_qs, urlsplit
from django.contrib.auth import get_user_model
from django.test import Client, TestCase, override_settings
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
        self.assertIn('📄 *View your invoice online:*', message)
        self.assertNotIn('View / download your invoice (PDF)', message)
        self.assertIn('Payment summary', message)
        self.assertNotEqual(CustomerInvoiceLink.objects.get(sale=self.sale).token_digest, url.rstrip('/').split('/')[-1])
        self.client.logout()
        return urlsplit(url).path

    def test_public_page_pdf_and_rotation(self):
        first = self.issue()
        response = self.client.get(first)
        self.assertContains(response, 'RNE-LINK-TEST')
        self.assertTrue(response['Content-Type'].startswith('text/html'))
        self.assertContains(response, '?format=pdf')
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

    def test_share_button_and_long_message_wording(self):
        from api.services.customer_invoice_link import whatsapp_url
        self.client.force_login(self.staff)
        response = self.client.get(self.invoice_url())
        self.assertContains(response, 'Share Invoice on WhatsApp')
        self.assertNotContains(response, 'WhatsApp Invoice + PDF Link')
        data = {'number': '923001234567', 'chat_url': 'https://wa.me/923001234567',
                'message': 'Long invoice ' * 1000, 'name': 'Test Customer',
                'reference': 'RNE-LINK-TEST'}
        url = 'https://raynoororganics.com/invoice/view/example/'
        message = parse_qs(urlsplit(whatsapp_url(data, url)).query)['text'][0]
        self.assertIn('*View your invoice online:*\n' + url, message)

    def test_staff_invoice_csrf_protected_share(self):
        client = Client(enforce_csrf_checks=True)
        client.force_login(self.staff)
        url = self.invoice_url()
        page = client.get(url, secure=True)
        self.assertEqual(page.status_code, 200)
        self.assertEqual(page['Referrer-Policy'], 'same-origin')
        token = client.cookies['csrftoken'].value
        payload = {'customer_link_action': 'share', 'csrfmiddlewaretoken': token}
        self.assertEqual(client.post(url, payload, secure=True).status_code, 403)
        self.assertEqual(client.post(url, payload, secure=True, HTTP_ORIGIN='https://evil.example').status_code, 403)
        self.assertFalse(CustomerInvoiceLink.objects.exists())
        response = client.post(url, payload, secure=True, HTTP_ORIGIN='https://testserver', HTTP_REFERER='https://testserver'+url)
        self.assertEqual(response.status_code, 302)
        self.assertEqual(response['Referrer-Policy'], 'no-referrer')
        message = parse_qs(urlsplit(response['Location']).query)['text'][0]
        public = client.get(urlsplit(message.splitlines()[-1]).path, secure=True)
        self.assertEqual(public['Referrer-Policy'], 'no-referrer')
        pdf = client.get(url+'?format=pdf', secure=True)
        self.assertEqual(pdf['Referrer-Policy'], 'no-referrer')
        response = client.post(url, {'customer_link_action':'revoke','csrfmiddlewaretoken':token}, secure=True, HTTP_REFERER='https://testserver'+url)
        self.assertEqual(response.status_code, 302)
        self.assertFalse(CustomerInvoiceLink.objects.exists())
