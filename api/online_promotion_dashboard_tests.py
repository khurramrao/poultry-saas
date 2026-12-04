from datetime import timedelta
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from api.models.online_shop import OnlinePromotion

class PromotionDashboardTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner=get_user_model().objects.create_superuser(username='promo_dashboard_owner',password='owner-secret-123')
        cls.staff=get_user_model().objects.create_user(username='promo_dashboard_staff',password='staff-secret-123',is_staff=True)
        cls.promo=OnlinePromotion.objects.create(code='DASH10',discount_type='percent',discount_value=10,ends_at=timezone.now()+timedelta(days=30))
    def setUp(self):
        self.url=reverse('raynoor_promotions')
    def payload(self):
        now=timezone.localtime()
        return dict(action='save',code='new10',discount_type='percent',discount_value='10',starts_at=now.strftime('%Y-%m-%dT%H:%M'),ends_at=(now+timedelta(days=30)).strftime('%Y-%m-%dT%H:%M'),minimum_subtotal='1500',maximum_discount='300',budget='5000',per_customer_limit='1',customer_limit_period='campaign',total_limit='50',eligibility='all',admin_password='owner-secret-123')
    def test_access(self):
        self.assertEqual(self.client.get(self.url).status_code,404)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(self.url).status_code,404)
        self.assertEqual(self.client.post(self.url,self.payload()).status_code,404)
    def test_dashboard_links_forms_and_history(self):
        self.client.force_login(self.owner)
        for query in ('','?new=1',f'?edit={self.promo.pk}',f'?duplicate={self.promo.pk}',f'?history={self.promo.pk}','?status=active&q=DASH'):
            self.assertContains(self.client.get(self.url+query),'Promotions &amp; Marketing')
        self.assertContains(self.client.get(reverse('raynoor_shop_setup')),self.url)
    def test_create_and_edit(self):
        self.client.force_login(self.owner)
        data=self.payload()
        self.assertRedirects(self.client.post(self.url,data),self.url)
        p=OnlinePromotion.objects.get(code='NEW10')
        self.assertFalse(p.is_active)
        data.update(id=p.pk,discount_value='5',is_active='on')
        self.assertRedirects(self.client.post(self.url,data),self.url)
        p.refresh_from_db(); self.assertEqual(p.discount_value,5); self.assertTrue(p.is_active)
    def test_password_and_invalid_terms(self):
        self.client.force_login(self.owner)
        data=self.payload(); data['admin_password']='wrong'
        self.assertContains(self.client.post(self.url,data),'Incorrect admin password')
        self.assertFalse(OnlinePromotion.objects.filter(code='NEW10').exists())
        data['admin_password']='owner-secret-123'; data['discount_value']='101'
        self.assertContains(self.client.post(self.url,data),'percentages cannot exceed 100')
        self.assertFalse(OnlinePromotion.objects.filter(code='NEW10').exists())
    def test_pause_resume(self):
        self.client.force_login(self.owner)
        data=dict(action='toggle',id=self.promo.pk,admin_password='wrong')
        self.client.post(self.url,data); self.promo.refresh_from_db(); self.assertTrue(self.promo.is_active)
        data['admin_password']='owner-secret-123'
        self.client.post(self.url,data); self.promo.refresh_from_db(); self.assertFalse(self.promo.is_active)
        self.client.post(self.url,data); self.promo.refresh_from_db(); self.assertTrue(self.promo.is_active)
