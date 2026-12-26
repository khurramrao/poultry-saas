from decimal import Decimal
from importlib import import_module
from types import SimpleNamespace

from django.apps import apps
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.cache import cache
from django.db import connection
from django.test import TestCase
from django.urls import resolve, reverse

from api.models.egg_pos import EggPOSProduct, EggPOSInventoryLot, EggPOSSupplier
from api.models.online_shop import OnlineOffer, OnlineTrafficDaily, OnlineDeliveryZone, OnlineOrder
from api.models.public_offer_urls import OnlineOfferSlug
from api.services.public_slugs import canonical_slug, set_offer_slug
from api.services.website_analytics import tracking_link
from api.views.customer_accounts import safe_customer_next


class PublicURLTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser(username='url-owner', password='StrongTestPassword-7')
        cls.product = EggPOSProduct.objects.create(name='Sidr Honey 250g', category='honey', sku='HONEY-SIDR-250', weight_grams=250)
        cls.offer = OnlineOffer.objects.create(product=cls.product, pack_size=1, price_per_pack=Decimal('1250'),
                                             title='RayNoor Premium Raw Sidr (Beri) Honey – 250g', is_active=True)
        supplier = EggPOSSupplier.objects.create(name='Honey supplier')
        EggPOSInventoryLot.objects.create(product=cls.product, supplier=supplier, source_type='purchase',
                    lot_code='URL-001', quantity_received=10, quantity_remaining=10, unit_cost=Decimal('400'))

    def setUp(self):
        cache.clear()

    def test_clean_routes_and_direct_links(self):
        self.assertEqual(reverse('raynoor_store'), '/shop/')
        self.assertEqual(reverse('raynoor_cart'), '/cart/')
        self.assertEqual(reverse('raynoor_checkout'), '/checkout/')
        self.assertEqual(reverse('raynoor_account'), '/my-account/')
        self.assertEqual(reverse('raynoor_order_lookup'), '/track-order/')
        self.assertEqual(reverse('raynoor_goats_public'), '/services/bakra-palai/')
        self.assertEqual(reverse('raynoor_product_detail', kwargs={'offer_id':self.offer.pk}), '/products/sidr-honey-250g/')
        self.assertEqual(reverse('raynoor_product_detail',args=[self.offer.pk]), '/products/sidr-honey-250g/')
        response = self.client.get('/shop/')
        self.assertContains(response, '/products/sidr-honey-250g/')
        self.assertContains(response, 'rel="canonical"')
        detail = self.client.get(reverse('raynoor_product_detail',args=[self.offer.pk]))
        self.assertContains(detail, 'Rs 1,250')
        self.assertContains(detail, 'href="https://raynoororganics.com/products/sidr-honey-250g/"')
        self.assertEqual(self.client.head(reverse('raynoor_product_detail',args=[self.offer.pk])).status_code, 200)
        self.assertTrue(tracking_link('whatsapp', offer_id=self.offer.pk).startswith(
            'https://raynoororganics.com/products/sidr-honey-250g/?'))

    def test_old_links_redirect_preserving_campaign_and_numeric_id(self):
        result = self.client.get('/api/shop/?utm_source=tiktok&flash=1')
        self.assertEqual(result.status_code, 301)
        self.assertEqual(result['Location'], '/shop/?utm_source=tiktok&flash=1')
        legacy = f'/api/shop/product/{self.offer.pk}/?utm_source=whatsapp'
        result = self.client.get(legacy, follow=True)
        self.assertEqual(result.redirect_chain, [('/products/sidr-honey-250g/?utm_source=whatsapp', 301)])
        self.assertEqual(result.status_code, 200)
        self.assertEqual(OnlineTrafficDaily.objects.filter(event='product', offer_key=self.offer.pk,
                                                       source='whatsapp').get().count, 1)
        self.assertEqual(self.client.get('/goats-qurbani/')['Location'], '/services/bakra-palai/')

    def test_new_and_old_cart_posts(self):
        for route in ('/api/shop/cart/update/', '/cart/update/'):
            result = self.client.post(route, {'offer_id':self.offer.pk,'count':'2'})
            self.assertEqual(result.status_code, 302)
            self.assertEqual(result['Location'], '/cart/')
            self.assertEqual(self.client.session['raynoor_cart'][str(self.offer.pk)], 2)
        self.assertEqual(self.client.get('/api/shop/cart/').status_code, 302)
        self.assertEqual(self.client.get('/api/shop/checkout/')['Location'], '/checkout/')
        self.assertIn('noindex', self.client.get('/cart/')['X-Robots-Tag'])
        self.assertIn('no-store', self.client.get('/cart/')['Cache-Control'])

    def test_title_edits_preserve_url_and_explicit_rename_redirects(self):
        old = reverse('raynoor_product_detail',args=[self.offer.pk])
        self.offer.title = 'Changed marketing title'
        self.offer.save(update_fields=['title'])
        self.assertEqual(reverse('raynoor_product_detail',args=[self.offer.pk]), old)
        set_offer_slug(self.offer, 'pure-sidr-honey-250g')
        self.assertEqual(self.client.get(old)['Location'], '/products/pure-sidr-honey-250g/')
        self.assertEqual(self.client.get(old).status_code, 301)
        self.assertEqual(reverse('raynoor_product_detail',args=[self.offer.pk]), '/products/pure-sidr-honey-250g/')
        with self.assertRaises(ValidationError):
            set_offer_slug(self.offer, 'sidr-honey-250g')
        second_product = EggPOSProduct.objects.create(name='Different Honey', category='honey', sku='OTHER')
        other = OnlineOffer.objects.create(product=second_product, pack_size=1, title='RayNoor Premium Raw Sidr (Beri) Honey – 250g', price_per_pack=1000)
        self.assertNotEqual(canonical_slug(other.pk), 'sidr-honey-250g')
        with self.assertRaises(ValidationError):
            set_offer_slug(other,'sidr-honey-250g')
        self.offer.is_active = False
        self.offer.save(update_fields=['is_active'])
        self.assertEqual(self.client.get(old).status_code, 404)
        self.assertEqual(self.client.get('/products/pure-sidr-honey-250g/').status_code, 404)
        self.assertEqual(self.client.get(f'/api/shop/product/{self.offer.pk}/').status_code, 404)

    def test_shop_setup_edits_slug_only_for_authorized_owner(self):
        data = {'kind':'offer','object_id':str(self.offer.pk), 'product':str(self.product.pk),
                'pack_size':'1','title':self.offer.title,'price_per_pack':'1250','sort_order':'0',
                'photo_fit':'contain','photo_position':'center','is_active':'on','public_slug':'sidr-honey-premium'}
        url = reverse('raynoor_shop_setup')
        self.assertEqual(self.client.post(url,data).status_code,404)
        self.client.force_login(self.owner)
        self.assertContains(self.client.get(url+'?offer='+str(self.offer.pk)), 'sidr-honey-250g')
        self.assertEqual(self.client.post(url,data).status_code,302)
        self.assertEqual(canonical_slug(self.offer.pk),'sidr-honey-premium')
        self.assertEqual(self.client.get('/products/sidr-honey-250g/')['Location'], '/products/sidr-honey-premium/')
        data['public_slug'] = '12345'
        self.assertContains(self.client.post(url,data), 'include a letter')
        self.assertEqual(canonical_slug(self.offer.pk),'sidr-honey-premium')

    def test_sitemap_current_public_urls_only(self):
        set_offer_slug(self.offer,'new-honey-250g')
        second_product = EggPOSProduct.objects.create(name='Draft Honey', category='honey', sku='DRAFT')
        draft = OnlineOffer.objects.create(product=second_product, pack_size=1, title='Draft Honey', price_per_pack=1000)
        r = self.client.get('/sitemap.xml')
        self.assertContains(r,'https://raynoororganics.com/shop/')
        self.assertContains(r,'https://raynoororganics.com/products/new-honey-250g/')
        self.assertNotContains(r,'/products/sidr-honey-250g/')
        self.assertNotContains(r,'/products/'+canonical_slug(draft.pk)+'/')
        self.assertNotContains(r,'/my-account/')
        self.assertNotContains(r,'/api/shop/')
        self.assertContains(self.client.get('/robots.txt'), 'Sitemap: https://raynoororganics.com/sitemap.xml')

    def test_google_callback_private_routes_and_safe_next(self):
        self.assertEqual(reverse('raynoor_google_callback'), '/api/shop/google/callback/')
        self.assertEqual(resolve('/api/shop/google/callback/').url_name,'raynoor_google_callback')
        self.assertEqual(safe_customer_next('/api/shop/checkout/'),'/checkout/')
        self.assertEqual(safe_customer_next(f'/api/shop/product/{self.offer.pk}/'),reverse('raynoor_product_detail',args=[self.offer.pk]))
        self.assertEqual(safe_customer_next(reverse('raynoor_product_detail',args=[self.offer.pk])),reverse('raynoor_product_detail',args=[self.offer.pk]))
        self.assertEqual(safe_customer_next('/staff/login/'),'')
        self.assertEqual(safe_customer_next('//attacker.example'),'')
        self.assertEqual(reverse('raynoor_staff_portal'),'/staff/login/')
        self.assertTrue(reverse('egg_pos_packing').startswith('/api/'))
        self.assertEqual(self.client.get('/my-account/').status_code,302)
        self.assertEqual(self.client.get('/api/shop/order/not-a-valid-token/').status_code,404)
        self.assertEqual(self.client.get('/track-order/not-a-valid-token/').status_code,404)
        self.assertEqual(self.client.get('/api/shop/reset-password/123/bad-token/').status_code,404)
        self.assertEqual(self.client.get('/my-account/reset-password/123/bad-token/').status_code,404)

    def test_migration_backfills_existing_offer(self):
        OnlineOfferSlug.objects.filter(offer=self.offer).delete()
        migration = import_module('api.migrations.0126_public_offer_urls')
        migration.populate_slugs(apps, SimpleNamespace(connection=connection))
        self.assertEqual(canonical_slug(self.offer.pk),'sidr-honey-250g')

    def test_old_checkout_post_and_old_private_links_still_work(self):
        zone = OnlineDeliveryZone.objects.create(name='Lahore URL test zone', delivery_fee=Decimal('100'), is_active=True, own_rider_allowed=True)
        self.client.post('/api/shop/cart/update/', {'offer_id':self.offer.pk,'count':1})
        response = self.client.post('/api/shop/checkout/', {
            'name':'Test Buyer', 'phone':'03001234567', 'address':'Lahore test address',
            'zone_id':zone.pk,
        })
        self.assertEqual(response.status_code, 302)
        order = OnlineOrder.objects.get()
        self.assertEqual(response.url, f'/track-order/{order.token}/')
        for path in (f'/api/shop/order/{order.token}/', response.url,
                     f'/api/shop/order/{order.token}/invoice/', f'/track-order/{order.token}/invoice/'):
            result = self.client.get(path)
            self.assertEqual(result.status_code,200)
            self.assertIn('noindex', result['X-Robots-Tag'])
            self.assertIn('no-store', result['Cache-Control'])

    def test_slug_includes_weight_when_title_does_not(self):
        product = EggPOSProduct.objects.create(name='Salted Butter', sku='SALT-BUTTER', category='butter', weight_grams=250)
        offer = OnlineOffer.objects.create(product=product, title='RayNoor Salted Butter', pack_size=1, price_per_pack=900)
        self.assertEqual(canonical_slug(offer.pk),'salted-butter-250g')
        OnlineOfferSlug.objects.filter(offer=offer).delete()
        offer.is_active=True
        offer.save(update_fields=['is_active'])
        self.assertEqual(self.client.get(f'/api/shop/product/{offer.pk}/')['Location'], '/products/salted-butter-250g/')

    def test_historical_slug_is_rejected_in_shop_setup(self):
        self.client.force_login(self.owner)
        set_offer_slug(self.offer, 'honey-new')
        data = {'kind':'offer','object_id':str(self.offer.pk), 'product':str(self.product.pk),
                'pack_size':'1','title':self.offer.title,'price_per_pack':'1250','sort_order':'0',
                'photo_fit':'contain','photo_position':'center','is_active':'on','public_slug':'sidr-honey-250g'}
        self.assertContains(self.client.post(reverse('raynoor_shop_setup'), data), 'Choose a new URL')
        self.assertEqual(canonical_slug(self.offer.pk), 'honey-new')

    def test_duplicate_title_gets_a_unique_stable_url(self):
        second = EggPOSProduct.objects.create(name='Another honey', sku='URL-HONEY-2', category='honey', weight_grams=250)
        other = OnlineOffer.objects.create(product=second, pack_size=1, title=self.offer.title,
                                           price_per_pack=950, is_active=True)
        self.assertEqual(canonical_slug(other.pk), 'sidr-honey-250g-2')
        self.assertEqual(self.client.get(f'/api/shop/product/{other.pk}/')['Location'],
                         '/products/sidr-honey-250g-2/')
