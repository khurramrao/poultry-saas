"""Public pages, product details, schema and privacy checks for search."""
from datetime import timedelta
from decimal import Decimal
from html import unescape
import json
import os
from unittest.mock import patch
import re
from xml.etree import ElementTree

from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from api.models.egg_pos import EggPOSInventoryLot, EggPOSProduct, EggPOSSupplier
from api.models.online_shop import OnlineDeliveryZone, OnlineOffer, OnlineOfferGalleryPhoto, OnlinePromotion
from api.services.public_slugs import set_offer_slug


@override_settings(RAYNOOR_PUBLIC_SITE_URL='https://raynoororganics.com/')
class ShopSearchTests(TestCase):
    origin = 'https://raynoororganics.com'

    @classmethod
    def setUpTestData(cls):
        cls.honey = EggPOSProduct.objects.create(name='Sidr Honey 250g', category='honey', sku='HNY250')
        cls.offer = OnlineOffer.objects.create(product=cls.honey, pack_size=1, is_active=True,
            title='Sidr Honey 250g', price_per_pack=Decimal('1250.00'), photo_mime='image/jpeg',
            photo_data=b'image', photo_updated_at=timezone.now(), description='## Sidr honey\n- **250g** jar')
        cls.ghee = EggPOSProduct.objects.create(name='Cow Ghee', category='ghee', sku='GHEE-500')
        cls.jar = OnlineOffer.objects.create(product=cls.ghee, pack_size=1, is_active=True,
            title='Cow Ghee 500g', price_per_pack=Decimal('1699.00'))
        cls.supplier = EggPOSSupplier.objects.create(name='Stock')
        cls.lot = EggPOSInventoryLot.objects.create(product=cls.honey, supplier=cls.supplier,
            source_type='purchase', lot_code='HNY-01', quantity_received=2, quantity_remaining=2,
            unit_cost=Decimal('600'))
        OnlineDeliveryZone.objects.create(name='Lahore', delivery_fee=100, minimum_order=1000, is_active=True)

    def page(self, url):
        response = self.client.get(url)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def graph(self, url):
        html = self.page(url)
        values = re.findall(r'<script type="application/ld\+json">(.*?)</script>', html, re.S)
        self.assertEqual(len(values), 1)
        data = json.loads(values[0])
        self.assertEqual(data['@context'], 'https://schema.org')
        return {node['@type']:node for node in data['@graph']}

    def sitemap(self):
        root = ElementTree.fromstring(self.client.get('/sitemap.xml').content)
        return [loc.text for loc in root.findall('.//{*}loc')]

    def test_home_and_shop_link_to_real_category_pages(self):
        for path in ['/', '/shop/']:
            html = self.page(path)
            for slug in ('desi-ghee', 'honey'):
                self.assertIn('href="/shop/'+slug+'/"',html)
            self.assertNotIn('href="/shop/eggs/"',html)
            self.assertNotIn('In development',html)
        self.assertEqual(self.graph('/')['WebSite']['url'],self.origin+'/')

    def test_category_filters_products_and_retains_cart(self):
        page = self.page('/shop/honey/')
        self.assertIn('href="/products/sidr-honey-250g/"',page)
        self.assertNotIn('Cow Ghee 500g',page)
        self.assertIn('aria-current="page"',page)
        self.assertIn('action="/cart/update/"',page)
        self.assertIn('href="/shop/desi-ghee/"',page)
        self.assertIn('Cow Ghee 500g',self.page('/shop/desi-ghee/'))
        self.assertEqual(self.client.get('/shop/unknown/').status_code,404)
        self.assertEqual(self.client.post('/shop/honey/').status_code,405)
        self.assertEqual(self.client.head('/shop/honey/').status_code,200)

    def test_only_published_categories_can_be_crawled(self):
        self.offer.is_active = False
        self.offer.save(update_fields=['is_active'])
        self.ghee.is_active = False
        self.ghee.save(update_fields=['is_active'])
        for path in ['/shop/honey/', '/shop/desi-ghee/']:
            self.assertNotIn(self.origin+path,self.sitemap())
            self.assertNotIn('href="'+path+'"',self.page('/'))
            self.assertEqual(self.client.get(path).status_code,404)
        self.assertEqual(self.client.get('/products/sidr-honey-250g/').status_code,404)

    def test_sitemap_pages_use_single_preferred_host_and_no_tracking(self):
        sitemap = self.sitemap()
        self.assertEqual(len(sitemap),len(set(sitemap)))
        self.assertIn(self.origin+'/shop/honey/',sitemap)
        self.assertIn(self.origin+'/shop/desi-ghee/',sitemap)
        for url in sitemap:
            self.assertTrue(url.startswith(self.origin+'/'))
            self.assertNotRegex(url,r'/(?:my-account|cart|api|checkout|track-order|staff)/')
            html = self.page(url[len(self.origin):]+'?utm_source=google')
            self.assertEqual(re.findall('<link rel="canonical" href="([^"]+)"',html),[url])
            self.assertEqual(len(re.findall(r'<h1[> ]',html)),1)
        self.assertIn('Sitemap: '+self.origin+'/sitemap.xml', self.page('/robots.txt'))

    def test_public_product_has_correct_price_photos_and_navigation(self):
        gallery = OnlineOfferGalleryPhoto.objects.create(offer=self.offer,photo_data=b'extra')
        path = '/products/sidr-honey-250g/'
        data = self.graph(path)
        product = data['Product']
        self.assertEqual(product['offers'],{'@type':'Offer','url':self.origin+path,
            'price':'1250.00','priceCurrency':'PKR','availability':'https://schema.org/InStock'})
        self.assertEqual(product['description'],'Sidr honey 250g jar')
        self.assertIn(self.origin+reverse('raynoor_offer_photo',args=[self.offer.pk])+'?v=',product['image'][0])
        self.assertEqual(product['image'][1],self.origin+reverse('raynoor_offer_gallery_photo',args=[gallery.pk]))
        self.assertIn('href="/shop/honey/"',self.page(path))
        self.assertEqual([node['item'] for node in data['BreadcrumbList']['itemListElement']],
                         [self.origin+'/shop/',self.origin+'/shop/honey/',self.origin+path])

    def test_no_invented_photo_or_ratings(self):
        self.assertNotIn('Product',self.graph('/products/cow-ghee-500g/'))
        self.assertNotIn('aggregateRating',self.graph('/products/sidr-honey-250g/')['Product'])

    def test_stock_price_prebooking_and_renames_follow_listing(self):
        self.lot.quantity_remaining=0
        self.lot.save(update_fields=['quantity_remaining'])
        path='/products/sidr-honey-250g/'
        self.assertEqual(self.graph(path)['Product']['offers']['availability'],'https://schema.org/OutOfStock')
        self.offer.prebooking_enabled=True
        self.offer.price_per_pack=Decimal('1125.55')
        self.offer.save(update_fields=['prebooking_enabled','price_per_pack'])
        set_offer_slug(self.offer,'beri-honey')
        self.assertEqual(self.client.get(path).status_code,301)
        data=self.graph('/products/beri-honey/')['Product']['offers']
        self.assertEqual(data['price'],'1125.55')
        self.assertEqual(data['availability'],'https://schema.org/PreOrder')
        self.assertEqual(data['url'],self.origin+'/products/beri-honey/')

    def test_flash_estimate_is_not_an_unconditional_offer(self):
        sale=OnlinePromotion.objects.create(code='DEC10',is_flash=True,discount_type='percent',
             discount_value=10,ends_at=timezone.now()+timedelta(hours=1),per_customer_limit=None)
        sale.products.add(self.honey)
        self.assertIn('data-rn-sale-price',self.page('/shop/honey/'))
        self.assertIn('data-filter="flash"',self.page('/shop/'))
        self.assertNotIn('Product',self.graph('/products/sidr-honey-250g/'))

    def test_product_text_is_escaped_inside_json_and_html(self):
        value='Test </script><script>alert(42)</script> & "'
        self.offer.title=value
        self.offer.seo_title='Our Sidr Honey in Lahore'
        self.offer.seo_description='Custom & specific information.'
        self.offer.save(update_fields=['title','seo_title','seo_description'])
        path='/products/sidr-honey-250g/'
        html=self.page(path)
        self.assertNotIn('</script><script>alert(42)',html)
        self.assertIn('<title>Our Sidr Honey in Lahore</title>',html)
        self.assertIn('content="Custom & specific information."',unescape(html))
        self.assertEqual(self.graph(path)['Product']['name'],value)

    def test_other_categories_can_be_found_and_hidden_when_unpublished(self):
        for code, slug, pack in [('egg','eggs',12), ('spices','spices',1),
                                 ('butter','butter',1), ('pantry','category-pantry',1)]:
            product = EggPOSProduct.objects.create(name=code, category=code, sku=code)
            item = OnlineOffer.objects.create(product=product, pack_size=pack, title=code+' pack',
                                               price_per_pack=300, is_active=True)
            path = '/shop/' + slug + '/'
            self.assertIn(self.origin+path, self.sitemap())
            self.assertIn('href="'+path+'"',self.page('/shop/'))
            self.assertIn('href="'+path+'"',self.page('/'))
            self.assertIn(code+' pack',self.page(path))
            item.is_active=False
            item.save(update_fields=['is_active'])
            self.assertEqual(self.client.get(path).status_code,404)

    def test_no_public_offer_when_delivery_is_disabled(self):
        OnlineDeliveryZone.objects.update(is_active=False)
        self.assertNotIn('Product',self.graph('/products/sidr-honey-250g/'))

    @override_settings(ALLOWED_HOSTS=['www.raynoororganics.com'])
    def test_www_links_prefer_same_domain_as_sitemap(self):
        for url in ('/', '/shop/', '/shop/honey/', '/products/sidr-honey-250g/'):
            response = self.client.get(url+'?utm_source=instagram', HTTP_HOST='www.raynoororganics.com', secure=True)
            self.assertContains(response, '<link rel="canonical" href="'+self.origin+url+'">',count=1)
            self.assertContains(response, 'property="og:url" content="'+self.origin+url+'"')

    @patch.dict(os.environ, {'RAYNOOR_META_PIXEL_ID': '1111111111111111'})
    def test_categories_use_the_existing_store_consent_controls_once(self):
        for path in ('/shop/', '/shop/honey/'):
            page = self.page(path)
            self.assertEqual(page.count('id="rn-cookie-banner"'), 1)
            self.assertEqual(page.count('id="rn-meta-config"'), 1)
            self.assertEqual(page.count('id="rn-cookie-settings"'), 1)

    def test_cart_and_checkout_stay_private(self):
        for path in ('/cart/', '/checkout/'):
            response = self.client.get(path)
            self.assertIn('noindex', response.get('X-Robots-Tag', ''))
            self.assertNotContains(response, 'application/ld+json',status_code=response.status_code)
