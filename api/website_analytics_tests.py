from datetime import date
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase, RequestFactory, SimpleTestCase
from django.contrib.auth.models import AnonymousUser
from django.urls import reverse
from api.models.online_shop import OnlineMarketingLink
from api.services.website_analytics import attribution, clean_slug, tracking_link
from api.services.ga4_reporting import reports


class WebsiteAnalyticsHelperTests(SimpleTestCase):
    def test_safe_links(self):
        self.assertEqual(clean_slug('RNVIP5'), 'rnvip5')
        self.assertEqual(clean_slug('03001234567'), '')
        self.assertEqual(clean_slug('someone@example.com'), '')
        self.assertIn('utm_source=whatsapp&utm_medium=message&utm_campaign=rnvip5', tracking_link('whatsapp','rnvip5'))
    def test_attribution_consent(self):
        req=RequestFactory().get('/')
        req.user=AnonymousUser()
        req.COOKIES={'rn_utm_source':'whatsapp','rn_utm_campaign':'rnvip5'}
        self.assertEqual(attribution(req), ('',''))
        req.COOKIES['rn_analytics_consent']='yes'
        self.assertEqual(attribution(req), ('whatsapp','rnvip5'))
        req.COOKIES['rn_utm_source']='unknown'
        self.assertEqual(attribution(req), ('',''))
    def test_missing_api_configuration(self):
        with patch.dict('os.environ', {'RAYNOOR_GA_PROPERTY_ID':'','RAYNOOR_GA_SERVICE_ACCOUNT_JSON':''}):
            self.assertEqual(reports(date(2026,12,1),date(2026,12,4)), {'state':'not_configured'})


class WebsiteAnalyticsDashboardTests(TestCase):
    def setUp(self):
        self.owner=get_user_model().objects.create_superuser(username='rn_analytics_owner',password='test-analytics-pass')
        self.url=reverse('raynoor_analytics')
    def test_owner_only(self):
        self.assertEqual(self.client.get(self.url).status_code,404)
        self.client.force_login(self.owner)
        with patch('api.views.website_analytics.reports',return_value={'state':'not_configured'}):
            response=self.client.get(self.url)
        self.assertContains(response,'Website Analytics &amp; Marketing Intelligence',html=False)
        self.assertContains(response,'utm_source=whatsapp')
    def test_save_and_remove_link(self):
        self.client.force_login(self.owner)
        response=self.client.post(self.url, {'action':'save','name':'VIP campaign','source':'whatsapp','campaign':'RNVIP5'})
        self.assertEqual(response.status_code,302)
        link=OnlineMarketingLink.objects.get()
        self.assertEqual(link.campaign,'rnvip5')
        self.client.post(self.url,{'action':'delete','link_id':link.pk})
        self.assertFalse(OnlineMarketingLink.objects.exists())
    def test_invalid_source(self):
        self.client.force_login(self.owner)
        self.client.post(self.url,{'action':'save','name':'Invalid','source':'invalid'})
        self.assertFalse(OnlineMarketingLink.objects.exists())


class WebsiteAnalyticsCheckoutTests(TestCase):
    def test_cart_and_order_attribution_without_tracking_private_page(self):
        from decimal import Decimal
        from api.models.egg_pos import EggPOSProduct, EggPOSInventoryLot, EggPOSSupplier
        from api.models.online_shop import OnlineOffer, OnlineDeliveryZone, OnlineOrder
        product=EggPOSProduct.objects.create(name='Test eggs',sku='ANALYTICS-EGGS',default_sale_price=Decimal('20'))
        supplier=EggPOSSupplier.objects.create(name='Analytics supplier')
        EggPOSInventoryLot.objects.create(product=product,supplier=supplier,source_type='purchase',lot_code='ANA-LOT',quantity_received=100,quantity_remaining=100,unit_cost=Decimal('14'))
        offer=OnlineOffer.objects.create(product=product,pack_size=12,price_per_pack=Decimal('250'),is_active=True)
        zone=OnlineDeliveryZone.objects.create(name='Analytics zone',delivery_fee=Decimal('100'),minimum_order=Decimal('100'),is_active=True)
        self.client.cookies['rn_analytics_consent']='yes'
        self.client.cookies['rn_utm_source']='whatsapp'
        self.client.cookies['rn_utm_campaign']='rnvip5'
        self.assertEqual(self.client.post(reverse('raynoor_cart_update'),{'offer_id':offer.pk,'count':4}).status_code,302)
        self.assertContains(self.client.get(reverse('raynoor_cart')),'ANALYTICS-EGGS')
        self.assertNotIn('rn_cart_event',self.client.session)
        response=self.client.post(reverse('raynoor_checkout'),{'name':'Test Buyer','phone':'03001234567','address':'Street 123, Lahore Pakistan','zone_id':zone.pk})
        self.assertEqual(response.status_code,302, response.content.decode(errors="replace")[:3000])
        order=OnlineOrder.objects.get()
        self.assertEqual((order.marketing_source,order.marketing_campaign),('whatsapp','rnvip5'))
        self.assertEqual(order.total,Decimal('1100'))
        self.assertNotContains(self.client.get(reverse('raynoor_order_tracking',kwargs={'token':order.token})),'G-X0Z6Q37YN1')
