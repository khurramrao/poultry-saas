"""RayNoor public account recovery regression tests. No staff/POS passwords are touched."""
import hashlib
from datetime import timedelta
from urllib.parse import unquote, urlparse, parse_qs

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.contrib.auth.hashers import check_password, make_password
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from api.models.online_shop import OnlineRetailAccount, OnlineRetailPasswordReset


@override_settings(ALLOWED_HOSTS=['testserver', 'raynoororganics.com'])
class RetailPasswordRecoveryTests(TestCase):
    def setUp(self):
        cache.clear()
        self.account = OnlineRetailAccount.objects.create(
            name='Customer One', phone='03001234567', password_hash=make_password('Old-Pass-57!')
        )
        self.staff = get_user_model().objects.create_user('stafftest', password='Staff-Pass-77!', is_staff=True)
        self.admin = get_user_model().objects.create_superuser('admintest', 'admin@example.com', 'Admin-Pass-77!')

    def create_request(self):
        return self.client.post(reverse('raynoor_retail_forgot_password'), {'phone': self.account.phone})

    def admin_issue(self, *, password='Admin-Pass-77!', checked=True, account_request=None):
        if account_request is None:
            account_request = OnlineRetailPasswordReset.objects.latest('pk')
        self.client.force_login(self.admin)
        return self.client.post(reverse('raynoor_admin_customer_resets'), {
            'reset_id': account_request.pk,
            'verified_customer': 'yes' if checked else 'no',
            'admin_password': password,
        })

    @staticmethod
    def extract_reset_path(response):
        wa = response.context['whatsapp_url']
        assert wa.startswith('https://wa.me/923001234567?text=')
        msg = parse_qs(urlparse(wa).query)['text'][0]
        link = msg.split('password reset link: ', 1)[1].split('\n', 1)[0]
        assert link.startswith('https://raynoororganics.com/my-account/reset-password/')
        return urlparse(link).path

    def test_forgot_password_is_on_signin_page(self):
        response = self.client.get(reverse('raynoor_retail_login'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Forgot password?')

    def test_public_request_is_generic_and_does_not_reset_password(self):
        response = self.create_request()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'Request received')
        self.assertEqual(OnlineRetailPasswordReset.objects.count(), 1)
        self.assertTrue(check_password('Old-Pass-57!', self.account.password_hash))
        # Unknown numbers get the same response, without creating a record.
        response2 = self.client.post(reverse('raynoor_retail_forgot_password'), {'phone': '03009999999'})
        self.assertEqual(response2.status_code, 200)
        self.assertContains(response2, 'Request received')
        self.assertEqual(OnlineRetailPasswordReset.objects.count(), 1)

    def test_unauthorized_users_cannot_view_or_issue_resets(self):
        self.create_request()
        url = reverse('raynoor_admin_customer_resets')
        self.assertEqual(self.client.get(url).status_code, 404)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertEqual(self.client.post(url, {'reset_id': 1, 'admin_password': 'Staff-Pass-77!'}).status_code, 404)
        self.assertEqual(OnlineRetailPasswordReset.objects.get().status, OnlineRetailPasswordReset.PENDING)

    def test_admin_identity_confirmation_and_password_required(self):
        self.create_request()
        self.admin_issue(checked=False)
        self.assertEqual(OnlineRetailPasswordReset.objects.get().status, OnlineRetailPasswordReset.PENDING)
        self.admin_issue(password='wrong')
        self.assertEqual(OnlineRetailPasswordReset.objects.get().status, OnlineRetailPasswordReset.PENDING)

    def test_valid_reset_is_one_time_and_invalidates_old_customer_sessions(self):
        self.client.post(reverse('raynoor_retail_login'), {'phone': self.account.phone, 'password': 'Old-Pass-57!'})
        self.assertEqual(self.client.get(reverse('raynoor_account')).status_code, 200)
        # Separate browser requests password reset and admin issues it.
        from django.test import Client
        customer2 = Client()
        customer2.post(reverse('raynoor_retail_forgot_password'), {'phone': self.account.phone})
        pending = OnlineRetailPasswordReset.objects.get()
        admin_client = Client()
        admin_client.force_login(self.admin)
        response = admin_client.post(reverse('raynoor_admin_customer_resets'), {
            'reset_id': pending.pk,
            'verified_customer': 'yes',
            'admin_password': 'Admin-Pass-77!',
        })
        path = self.extract_reset_path(response)
        self.assertEqual(customer2.get(path).status_code, 200)
        posted = customer2.post(path, {'password': 'Better-New-Pass-81!', 'confirm_password': 'Better-New-Pass-81!'})
        self.assertEqual(posted.status_code, 302)
        self.account.refresh_from_db()
        self.assertFalse(check_password('Old-Pass-57!', self.account.password_hash))
        self.assertTrue(check_password('Better-New-Pass-81!', self.account.password_hash))
        self.assertEqual(customer2.get(path).status_code, 400)
        self.assertEqual(self.client.get(reverse('raynoor_account')).status_code, 302)  # old signed-in session revoked
        self.assertEqual(customer2.post(reverse('raynoor_retail_login'), {
            'phone': self.account.phone, 'password': 'Better-New-Pass-81!',
        }).status_code, 302)
        self.assertEqual(customer2.get(reverse('raynoor_account')).status_code, 200)

    def test_expired_token_and_invalid_password_cannot_reset(self):
        self.create_request()
        response = self.admin_issue()
        path = self.extract_reset_path(response)
        record = OnlineRetailPasswordReset.objects.get()
        self.client.logout()
        self.assertEqual(self.client.post(path, {
            'password': 'First-New-Pass-81!', 'confirm_password': 'mismatch',
        }).status_code, 200)
        self.assertEqual(OnlineRetailPasswordReset.objects.get().status, OnlineRetailPasswordReset.ISSUED)
        record.expires_at = timezone.now() - timedelta(seconds=5)
        record.save(update_fields=['expires_at'])
        self.assertEqual(self.client.post(path, {
            'password': 'First-New-Pass-81!', 'confirm_password': 'First-New-Pass-81!',
        }).status_code, 400)
        self.account.refresh_from_db()
        self.assertTrue(check_password('Old-Pass-57!', self.account.password_hash))
