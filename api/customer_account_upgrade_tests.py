from unittest.mock import patch
from decimal import Decimal
from urllib.parse import urlparse, parse_qs
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password, check_password
from django.core.cache import cache
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from api.models.online_shop import OnlineRetailAccount, OnlineSavedAddress, OnlineDeliveryZone, OnlineInvoiceAccess
from api.models.egg_pos import EggPOSSale
from api.views.customer_accounts import make_token


@override_settings(ALLOWED_HOSTS=['testserver'])
class CustomerAccountUpgradeTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.account = OnlineRetailAccount.objects.create(name='Customer A', phone='03001112233', email='a@example.com', password_hash=make_password('Strong-test-2026!'))
        cls.other = OnlineRetailAccount.objects.create(name='Customer B', phone='03001112234', password_hash=make_password('Strong-test-2026!'))
        cls.zone = OnlineDeliveryZone.objects.create(name='Test Lahore', delivery_fee=Decimal('100'), is_active=True)
        cls.owner = get_user_model().objects.create_superuser('testowner', 'owner@example.com', 'Owner-test-2026!')
        cls.sale = EggPOSSale.objects.create(sale_number='RNE-TEST1', customer_name='Customer A', customer_phone=cls.account.phone, created_by=cls.owner, net_total=Decimal('1200'), subtotal=Decimal('1200'))

    def setUp(self):
        cache.clear()

    def login(self, account=None, client=None):
        account = account or self.account
        client = client or self.client
        return client.post(reverse('raynoor_retail_login'), {'phone': account.phone, 'password': 'Strong-test-2026!'})

    def test_portals_and_customer_session_are_separate(self):
        self.assertContains(self.client.get(reverse('home')), 'My Account')
        self.assertContains(self.client.get(reverse('raynoor_staff_portal')), 'Staff Portal')
        self.assertContains(self.client.get(reverse('raynoor_investor_portal')), 'Investor Login')
        self.assertEqual(self.login().status_code, 302)
        self.assertContains(self.client.get(reverse('raynoor_account')), 'My Invoices')
        self.assertNotIn('_auth_user_id', self.client.session)
        self.assertEqual(self.client.get(reverse('raynoor_invoice_access_admin')).status_code, 404)

    def test_email_signin_only_after_verification(self):
        url = reverse('raynoor_retail_login')
        self.assertEqual(self.client.post(url, {'identifier': 'a@example.com', 'password': 'Strong-test-2026!'}).status_code, 200)
        self.account.verified_email = 'a@example.com'; self.account.save(update_fields=['verified_email'])
        self.assertEqual(self.client.post(url, {'identifier': 'A@EXAMPLE.COM', 'password': 'Strong-test-2026!'}).status_code, 302)

    def test_verify_requires_matching_account(self):
        token = make_token(self.account, 'verify')
        url = reverse('raynoor_verify_email', args=[token])
        self.login(self.other)
        self.client.post(url)
        self.account.refresh_from_db(); self.assertIsNone(self.account.verified_email)
        self.client.post(reverse('raynoor_retail_logout')); self.login()
        self.assertEqual(self.client.post(url).status_code, 302)
        self.account.refresh_from_db(); self.assertEqual(self.account.verified_email, 'a@example.com')

    def test_password_reset_is_single_use_and_revokes_sessions(self):
        self.account.verified_email = self.account.email; self.account.save(update_fields=['verified_email'])
        self.login()
        second = Client()
        url = reverse('raynoor_email_reset', args=[make_token(self.account, 'reset')])
        data = {'password': 'New-strong-2026!', 'confirmation': 'New-strong-2026!'}
        self.assertEqual(second.post(url, data).status_code, 302)
        self.account.refresh_from_db(); self.assertTrue(check_password(data['password'], self.account.password_hash))
        self.assertEqual(second.post(url, data).status_code, 200)
        self.assertEqual(self.client.get(reverse('raynoor_account')).status_code, 302)

    def test_address_ownership(self):
        address = OnlineSavedAddress.objects.create(account=self.other, zone=self.zone, label='Home', address='House 20, Test Lahore')
        self.login()
        self.assertEqual(self.client.post(reverse('raynoor_profile'), {'action':'delete_address','address_id':address.pk}).status_code, 404)
        self.assertTrue(OnlineSavedAddress.objects.filter(pk=address.pk).exists())
        self.assertEqual(self.client.post(reverse('raynoor_profile'), {'action':'address','zone':self.zone.pk,'label':'Office','address':'Office 20, Test Lahore'}).status_code, 302)
        self.assertEqual(self.account.addresses.count(), 1)

    def test_invoice_not_granted_by_phone_and_owner_approval(self):
        self.login(); url=reverse('raynoor_account_invoice', args=[self.sale.pk])
        self.assertEqual(self.client.get(url).status_code, 404)
        admin=Client(); admin.force_login(self.owner)
        result=admin.post(reverse('raynoor_invoice_access_admin'), {'phone':self.account.phone,'invoice':self.sale.sale_number,'verified':'yes','password':'Owner-test-2026!'})
        self.assertEqual(result.status_code,302)
        self.assertTrue(OnlineInvoiceAccess.objects.filter(account=self.account,sale=self.sale).exists())
        self.assertEqual(self.client.get(url).status_code,200)
        other=Client(); self.login(self.other, other); self.assertEqual(other.get(url).status_code,404)
        self.sale.is_reversed=True; self.sale.save(update_fields=['is_reversed'])
        self.assertEqual(self.client.get(url).status_code,404)

    @patch('api.views.customer_accounts.google_config', return_value=('test-client','test-secret','https://raynoororganics.com/api/shop/google/callback/'))
    @patch('api.views.customer_accounts.google_identity')
    def test_google_state_and_no_phone_takeover(self, identity, config):
        import time
        identity.return_value={'sub':'new-sub','email':'google@example.com','name':'Google customer','time':int(time.time())}
        start=reverse('raynoor_google_start'); callback=reverse('raynoor_google_callback')
        self.client.post(start)
        self.client.get(callback, {'state':'wrong','code':'test'})
        identity.assert_not_called()
        response=self.client.post(start)
        state=parse_qs(urlparse(response.url).query)['state'][0]
        self.client.get(callback, {'state':state,'code':'test'})
        result=self.client.post(reverse('raynoor_google_complete'), {'name':'Google customer','phone':self.account.phone})
        self.assertEqual(result.status_code,200)
        self.account.refresh_from_db(); self.assertIsNone(self.account.google_subject)
        self.assertNotIn('raynoor_retail_account', self.client.session)
        result=self.client.post(reverse('raynoor_google_complete'), {'name':'Google customer','phone':'03001112235'})
        self.assertEqual(result.status_code,302)
        self.assertTrue(OnlineRetailAccount.objects.filter(google_subject='new-sub').exists())
        self.assertNotIn('_auth_user_id', self.client.session)
