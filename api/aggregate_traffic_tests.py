from django.test import TestCase
from django.urls import reverse
from api.models.online_shop import OnlineTrafficDaily

class AggregateTrafficTests(TestCase):
    def test_automatic_counts_without_consent(self):
        url=reverse('raynoor_store')+'?utm_source=whatsapp'
        for _ in range(2):
            self.assertEqual(self.client.get(url).status_code,200)
        self.assertEqual(OnlineTrafficDaily.objects.get(event='store',source='whatsapp').count,2)
    def test_privacy_signal(self):
        self.client.get(reverse('raynoor_store'),HTTP_SEC_GPC='1')
        self.assertFalse(OnlineTrafficDaily.objects.exists())
    def test_remove_missing_offer(self):
        session=self.client.session
        session['raynoor_cart']={'999999':1}
        session.save()
        response=self.client.post(reverse('raynoor_cart_update'),{'offer_id':999999,'count':0})
        self.assertEqual(response.status_code,302)
        self.assertEqual(self.client.session['raynoor_cart'],{})
