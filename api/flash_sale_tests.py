from datetime import timedelta
from decimal import Decimal
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from django.contrib.auth import get_user_model
from api.models.egg_pos import EggPOSProduct, EggPOSInventoryLot, EggPOSSupplier
from api.models.online_shop import OnlineOffer, OnlinePromotion, OnlineOrder, OnlineDeliveryZone
from api.services.online_shop import checkout_order, action_order
from api.services.flash_sales import quote_flash


class FlashSaleTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.owner = get_user_model().objects.create_superuser(username='flash-owner', password='flash-owner-password')
        cls.product = EggPOSProduct.objects.create(name='Flash honey', sku='FLASH-HONEY', category='honey')
        cls.other = EggPOSProduct.objects.create(name='Regular ghee', sku='FLASH-GHEE', category='ghee')
        supplier = EggPOSSupplier.objects.create(name='Flash stock')
        for p in (cls.product, cls.other):
            EggPOSInventoryLot.objects.create(product=p, supplier=supplier, source_type='purchase', lot_code=p.sku, quantity_received=30, quantity_remaining=30, unit_cost=Decimal('700'))
        cls.offer = OnlineOffer.objects.create(product=cls.product, pack_size=1, price_per_pack=Decimal('1250'), is_active=True)
        cls.other_offer = OnlineOffer.objects.create(product=cls.other, pack_size=1, price_per_pack=Decimal('1500'), is_active=True)
        cls.zone = OnlineDeliveryZone.objects.create(name='Flash Lahore', delivery_fee=Decimal('100'), minimum_order=0, is_active=True)
        cls.flash = OnlinePromotion.objects.create(code='FLASH10', is_flash=True, discount_type='percent', discount_value=10, ends_at=timezone.now()+timedelta(hours=8), per_customer_limit=None, flash_pack_limit=3, budget=Decimal('375'))
        cls.flash.products.add(cls.product)
        cls.private = OnlinePromotion.objects.create(code='VIP5', discount_type='percent', discount_value=5, ends_at=timezone.now()+timedelta(days=1), per_customer_limit=None)

    def order(self, *, cart=None, code='', flash_code='FLASH10', discount='125', phone='03001234567'):
        return checkout_order(cart or {str(self.offer.pk):1}, account=None, name='Flash Buyer', phone=phone, address='Test street Lahore', zone=self.zone, note='', promo_code=code, expected_flash_code=flash_code, expected_discount=discount)

    def add(self):
        self.client.post(reverse('raynoor_cart_update'), {'offer_id':self.offer.pk, 'count':1})

    def payload(self):
        return {'name':'Flash Buyer', 'phone':'03001234567', 'address':'Test street Lahore', 'zone_id':self.zone.pk, 'quoted_flash_code':'FLASH10', 'quoted_flash_discount':'125.00'}

    def test_store_home_detail_and_cart_show_scoped_sale(self):
        store=self.client.get(reverse('raynoor_store'))
        self.assertContains(store, 'RayNoor Flash Sale')
        self.assertContains(store, '1,125.00')
        self.assertContains(store, 'Save up to Rs 125')
        self.assertContains(store, 'data-rn-sale-badge>', count=1)
        self.assertContains(store, 'data-rn-hours>--</b>')
        self.assertContains(store, 'data-rn-minutes>--</b>')
        self.assertContains(store, 'data-rn-seconds>--</b>')
        self.assertContains(store, self.flash.ends_at.astimezone(timezone.get_current_timezone()).isoformat(timespec='seconds')[:19])
        self.assertEqual(sum(bool(r['flash']) for r in store.context['products']),1)
        self.assertContains(self.client.get(reverse('home')), 'RayNoor Flash Sale')
        detail = self.client.get(reverse('raynoor_product_detail', args=[self.offer.pk]))
        self.assertContains(detail, '1,125.00')
        self.assertContains(detail, 'data-rn-sale-badge>')
        self.assertContains(detail, 'This offer ends in')
        self.assertContains(detail, 'Flash sale terms')
        self.assertNotContains(self.client.get(reverse('raynoor_product_detail', args=[self.other_offer.pk])), 'data-rn-sale-price data-expiry=')
        self.add()
        self.assertContains(self.client.get(reverse('raynoor_cart')), 'Estimated flash sale savings')
        self.assertContains(self.client.get(reverse('raynoor_checkout')), 'Flash sale savings applied')
        self.assertEqual(self.client.post(reverse('raynoor_checkout'), self.payload()).status_code,302)
        order=OnlineOrder.objects.get(); self.assertEqual(order.total,Decimal('1225')); self.assertEqual(order.flash_packs,1)

    def test_expiry_requires_review(self):
        self.add(); self.client.get(reverse('raynoor_checkout'))
        OnlinePromotion.objects.filter(pk=self.flash.pk).update(ends_at=timezone.now()-timedelta(seconds=1))
        response=self.client.post(reverse('raynoor_checkout'), self.payload())
        self.assertContains(response,'Flash sale availability changed')
        self.assertFalse(OnlineOrder.objects.exists())
        self.assertNotContains(self.client.get(reverse('raynoor_store')), 'data-rn-sale-price data-expiry=')
        self.assertEqual(self.client.post(reverse('raynoor_checkout'),dict(self.payload(),quoted_flash_code='',quoted_flash_discount='0')).status_code,302)
        self.assertEqual(OnlineOrder.objects.get().total,Decimal('1350'))

    def test_limits_cancellation_and_order_snapshot(self):
        a=self.order(cart={str(self.offer.pk):2},discount='250')
        self.assertEqual(a.flash_packs,2)
        with self.assertRaises(ValueError): self.order(cart={str(self.offer.pk):2},discount='250')
        b=self.order(phone='03001234568')
        self.assertEqual(b.promo_discount,125)
        with self.assertRaises(ValueError): self.order()
        action_order(a.pk,self.owner,'cancel',reason='test')
        self.assertEqual(self.order().promo_discount,125)
        self.flash.refresh_from_db(); self.flash.products.clear()
        b.refresh_from_db(); self.assertEqual(b.flash_packs,1); self.assertEqual(b.promo_discount,125)

    def test_private_coupon_never_stacks_and_public_code_not_manual(self):
        a=self.order(code='VIP5',discount='62.50')
        self.assertEqual(a.promo_discount,Decimal('62.50')); self.assertEqual(a.flash_packs,0)
        with self.assertRaises(ValueError): self.order(code='FLASH10')

    def test_scope_best_single_and_confirmed_price(self):
        second=OnlinePromotion.objects.create(code='FLASH20',is_flash=True,discount_type='percent',discount_value=20,ends_at=timezone.now()+timedelta(hours=1),per_customer_limit=None)
        second.products.add(self.other)
        order=self.order(cart={str(self.offer.pk):1,str(self.other_offer.pk):1},flash_code='FLASH20',discount='300')
        self.assertEqual(order.promo_discount,300); self.assertEqual(order.flash_packs,1)
        self.assertEqual(order.total,Decimal('2550'))
        action_order(order.pk,self.owner,'confirm'); action_order(order.pk,self.owner,'pack')
        action_order(order.pk,self.owner,'dispatch',delivery_method='third',rider_name='Test courier')
        order=action_order(order.pk,self.owner,'deliver')
        self.assertEqual(order.pos_sale.discount_amount,Decimal('300')); self.assertEqual(order.pos_sale.net_total,Decimal('2550'))

    def test_owner_form_requires_scope_and_password(self):
        self.client.force_login(self.owner)
        url=reverse('raynoor_promotions')
        self.assertContains(self.client.get(url+'?new=1&flash=1'),'Create Flash Sale')
        now=timezone.localtime(); data={'action':'save','code':'PUBLIC25','is_flash':'on','show_on_home':'on','is_active':'on','discount_type':'percent','discount_value':'25','starts_at':(now-timedelta(minutes=1)).strftime('%Y-%m-%dT%H:%M'),'ends_at':(now+timedelta(hours=2)).strftime('%Y-%m-%dT%H:%M'),'minimum_subtotal':'0','customer_limit_period':'campaign','eligibility':'all','admin_password':'flash-owner-password'}
        self.assertContains(self.client.post(url,data),'Select at least one product')
        self.assertFalse(OnlinePromotion.objects.filter(code='PUBLIC25').exists())
        data['products']=[self.product.pk]; data['flash_pack_limit']='10'
        self.assertRedirects(self.client.post(url,data),url)
        self.assertTrue(OnlinePromotion.objects.get(code='PUBLIC25').is_flash)
        self.assertContains(self.client.get(url),'Copy WhatsApp link')

    def test_schedule_and_customer_limits(self):
        self.flash.starts_at=timezone.now()+timedelta(hours=1);self.flash.save()
        self.assertIsNone(quote_flash([(self.product,Decimal('1250'),1)],Decimal('1250'))[0])
        self.flash.starts_at=timezone.now()-timedelta(hours=1);self.flash.per_customer_limit=1;self.flash.save()
        self.order()
        self.assertIsNone(quote_flash([(self.product,Decimal('1250'),1)],Decimal('1250'),'03001234567')[0])
        self.assertEqual(quote_flash([(self.product,Decimal('1250'),1)],Decimal('1250'),'03001234568')[1],125)
