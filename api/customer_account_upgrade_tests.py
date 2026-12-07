from unittest.mock import patch
from decimal import Decimal
from urllib.parse import urlparse, parse_qs
from django.contrib.auth import get_user_model
from django.contrib.auth.hashers import make_password, check_password
from django.core.cache import cache
from django.test import TestCase, Client, override_settings
from django.urls import reverse
from api.models.online_shop import OnlineRetailAccount, OnlineSavedAddress, OnlineDeliveryZone, OnlineInvoiceAccess, OnlineOffer, OnlineOrder
from api.models.egg_pos import EggPOSSale, EggPOSProduct, EggPOSSupplier, EggPOSInventoryLot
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
        identity.return_value={'sub':'new-sub','email':'google-test@gmail.com','name':'Google customer','time':int(time.time())}
        start=reverse('raynoor_google_start'); callback=reverse('raynoor_google_callback')
        self.client.post(start)
        self.client.get(callback, {'state':'wrong','code':'test'})
        identity.assert_not_called()
        product=EggPOSProduct.objects.create(name='Test eggs',sku='ACCT-CHECKOUT',default_sale_price=Decimal('20'))
        supplier=EggPOSSupplier.objects.create(name='Account test supplier')
        EggPOSInventoryLot.objects.create(product=product,supplier=supplier,source_type='purchase',lot_code='ACCT-CHECKOUT',quantity_received=100,quantity_remaining=100,unit_cost=Decimal('14'))
        offer=OnlineOffer.objects.create(product=product,pack_size=12,price_per_pack=Decimal('1000'),is_active=True)
        self.client.post(reverse('raynoor_cart_update'), {'offer_id':offer.pk,'count':1})
        checkout=reverse('raynoor_checkout')
        response=self.client.post(start, {'next':checkout})
        state=parse_qs(urlparse(response.url).query)['state'][0]
        result=self.client.get(callback, {'state':state,'code':'test'})
        self.assertRedirects(result,checkout,fetch_redirect_response=False)
        google=OnlineRetailAccount.objects.get(google_subject='new-sub')
        self.assertIsNone(google.phone)
        self.assertEqual(google.verified_email,'google-test@gmail.com')
        self.assertEqual(self.client.session['raynoor_retail_account'],google.pk)
        self.assertNotIn('_auth_user_id',self.client.session)
        self.assertEqual(self.client.session['raynoor_cart'],{str(offer.pk):1})
        self.assertContains(self.client.get(checkout),'Required for delivery and WhatsApp updates.')
        form={'name':'Google customer','phone':self.account.phone,'address':'House 10, Test Lahore','zone_id':self.zone.pk,'save_address':'1'}
        self.assertContains(self.client.post(checkout,form),'This mobile number cannot be saved')
        google.refresh_from_db(); self.assertIsNone(google.phone)
        self.assertFalse(OnlineOrder.objects.exists())
        self.assertFalse(google.addresses.exists())
        self.account.refresh_from_db();self.assertIsNone(self.account.google_subject)
        form['phone']=''
        self.assertContains(self.client.post(checkout,form),'Enter a valid Pakistani mobile number')
        form['phone']='+923001112235'
        form['address']='short'
        self.assertContains(self.client.post(checkout,form),'Enter a complete Lahore delivery address')
        google.refresh_from_db();self.assertIsNone(google.phone)
        form['address']='House 10, Test Lahore'
        # An order-level failure after binding the phone must roll it back.
        self.zone.minimum_order=Decimal('2000'); self.zone.save(update_fields=['minimum_order'])
        self.assertContains(self.client.post(checkout,form),'Minimum retail order')
        google.refresh_from_db();self.assertIsNone(google.phone)
        self.assertFalse(google.addresses.exists())
        self.zone.minimum_order=Decimal('1000');self.zone.save(update_fields=['minimum_order'])
        result=self.client.post(checkout,form)
        self.assertEqual(result.status_code,302)
        google.refresh_from_db();self.assertEqual(google.phone,'03001112235')
        order=OnlineOrder.objects.get();self.assertEqual(order.account_id,google.pk)
        self.assertEqual(order.customer_phone,google.phone)
        self.assertEqual(google.addresses.count(),1)
        self.assertEqual(self.client.get(reverse('raynoor_account_invoice',args=[self.sale.pk])).status_code,404)
        self.client.post(reverse('raynoor_retail_logout'))
        response=self.client.post(start, {'next':reverse('raynoor_store')})
        state=parse_qs(urlparse(response.url).query)['state'][0]
        self.assertRedirects(self.client.get(callback,{'state':state,'code':'test'}),reverse('raynoor_store'),fetch_redirect_response=False)
        self.assertEqual(self.client.session['raynoor_retail_account'],google.pk)
        self.assertEqual(OnlineRetailAccount.objects.filter(google_subject='new-sub').count(),1)

    @patch('api.views.customer_accounts.google_config', return_value=('test-client','test-secret','https://raynoororganics.com/api/shop/google/callback/'))
    @patch('api.views.customer_accounts.google_identity')
    def test_multiple_phone_less_google_accounts_and_safe_return(self, identity, config):
        import time
        for index in range(2):
            c=Client()
            identity.return_value={'sub':f'new-{index}','email':f'new-{index}@gmail.com','name':'Google customer','time':int(time.time())}
            response=c.post(reverse('raynoor_google_start'), {'next':'//evil.example/path'})
            state=parse_qs(urlparse(response.url).query)['state'][0]
            result=c.get(reverse('raynoor_google_callback'),{'state':state,'code':'test'})
            self.assertRedirects(result,reverse('raynoor_store'),fetch_redirect_response=False)
            self.assertNotIn('_auth_user_id',c.session)
        self.assertEqual(OnlineRetailAccount.objects.filter(phone__isnull=True).count(),2)

    @patch('api.views.customer_accounts.google_config', return_value=('test-client','test-secret','https://raynoororganics.com/api/shop/google/callback/'))
    @patch('api.views.customer_accounts.google_identity')
    def test_google_does_not_claim_existing_verified_email(self, identity, config):
        import time
        self.account.verified_email='existing@gmail.com';self.account.save(update_fields=['verified_email'])
        identity.return_value={'sub':'unknown-sub','email':'existing@gmail.com','name':'Existing customer','time':int(time.time())}
        response=self.client.post(reverse('raynoor_google_start'))
        state=parse_qs(urlparse(response.url).query)['state'][0]
        result=self.client.get(reverse('raynoor_google_callback'), {'state':state,'code':'test'})
        self.assertRedirects(result,reverse('raynoor_retail_login'),fetch_redirect_response=False)
        self.assertNotIn('raynoor_retail_account',self.client.session)
        self.account.refresh_from_db();self.assertIsNone(self.account.google_subject)
