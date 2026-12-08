import csv
from datetime import timedelta
from decimal import Decimal
from io import StringIO
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.contrib.auth import get_user_model
from api.models.egg_pos import EggPOSProduct, EggPOSInventoryLot
from api.models.online_shop import OnlineOffer, OnlineDeliveryZone, OnlinePromotion


class MetaCatalogueTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser(username='catalog-owner', password='catalog-test-password')
        cls.product = EggPOSProduct.objects.create(name='Sidr Honey', sku='HONEY-SIDR-250', category='honey')
        cls.offer = OnlineOffer.objects.create(product=cls.product, title='Sidr Honey 250g', description='**Premium honey**', pack_size=1, price_per_pack=Decimal('1250'), is_active=True, meta_catalogue_enabled=True, photo_data=b'photo', photo_mime='image/jpeg')
        cls.lot = EggPOSInventoryLot.objects.create(product=cls.product, source_type='packing', lot_code='CATALOG-HONEY', quantity_received=5, quantity_remaining=5, unit_cost=Decimal('700'))
        cls.egg = EggPOSProduct.objects.create(name='Eggs', sku='EGG-TEST', category='egg')
        OnlineOffer.objects.create(product=cls.egg, pack_size=12, price_per_pack=575, is_active=True, meta_catalogue_enabled=True, photo_data=b'photo', photo_mime='image/jpeg')
        OnlineDeliveryZone.objects.create(name='Catalog Lahore', delivery_fee=300, is_active=True)

    def rows(self):
        r = self.client.get(reverse('raynoor_meta_catalogue'))
        self.assertEqual(r.status_code, 200)
        return list(csv.DictReader(StringIO(r.content.decode('utf-8'))))

    def test_public_feed_matches_pixel_sku_and_excludes_eggs(self):
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['id'], 'HONEY-SIDR-250')
        self.assertEqual(rows[0]['price'], '1250.00 PKR')
        self.assertEqual(rows[0]['custom_label_0'], 'Honey')
        self.assertEqual(rows[0]['description'], 'Premium honey')
        self.assertEqual(rows[0]['availability'], 'in stock')
        self.assertEqual(rows[0]['link'], 'https://raynoororganics.com' + reverse('raynoor_product_detail', args=[self.offer.pk]))

    def test_stock_and_opt_out_do_not_unpublish(self):
        EggPOSInventoryLot.objects.filter(pk=self.lot.pk).update(quantity_remaining=0)
        self.assertEqual(self.rows()[0]['availability'], 'out of stock')
        OnlineOffer.objects.filter(pk=self.offer.pk).update(meta_catalogue_enabled=False)
        self.assertEqual(self.rows(), [])
        self.offer.refresh_from_db()
        self.assertTrue(self.offer.is_active)

    def test_public_sale_price_and_expiry(self):
        p = OnlinePromotion.objects.create(code='CATALOG15', is_flash=True, discount_type='percent', discount_value=15, ends_at=timezone.now()+timedelta(hours=2), per_customer_limit=None)
        p.products.add(self.product)
        self.assertEqual(self.rows()[0]['sale_price'], '1062.50 PKR')
        OnlinePromotion.objects.filter(pk=p.pk).update(ends_at=timezone.now()-timedelta(seconds=1))
        self.assertEqual(self.rows()[0]['sale_price'], '')

    def test_private_coupon_never_exposed(self):
        OnlinePromotion.objects.create(code='PRIVATE10', is_flash=False, discount_type='percent', discount_value=10, ends_at=timezone.now()+timedelta(hours=2))
        self.assertEqual(self.rows()[0]['sale_price'], '')

    def test_owner_can_opt_in_without_changing_website_availability(self):
        self.client.force_login(self.owner)
        response = self.client.post(reverse('raynoor_shop_setup'), {'kind':'offer', 'object_id':self.offer.pk, 'product':self.product.pk, 'pack_size':1, 'price_per_pack':'1250', 'sort_order':0, 'is_active':'on', 'meta_catalogue_enabled':'on'})
        self.assertEqual(response.status_code,302)
        self.offer.refresh_from_db()
        self.assertTrue(self.offer.meta_catalogue_enabled)
        self.assertTrue(self.offer.is_active)

    def test_spice_category_label_is_independent_of_title(self):
        for sku, name in [('CHILLI-TEST', 'Red Chilli Flakes'), ('TURMERIC-TEST', 'Turmeric Powder')]:
            product = EggPOSProduct.objects.create(name=name, sku=sku, category='spices')
            OnlineOffer.objects.create(product=product, title=name, pack_size=1,
                                       price_per_pack=Decimal('249'), is_active=True,
                                       meta_catalogue_enabled=True, photo_data=b'photo',
                                       photo_mime='image/jpeg')
        labels = {row['id']: row['custom_label_0'] for row in self.rows()}
        self.assertEqual(labels['CHILLI-TEST'], 'Spices')
        self.assertEqual(labels['TURMERIC-TEST'], 'Spices')
        self.assertEqual(labels['HONEY-SIDR-250'], 'Honey')
