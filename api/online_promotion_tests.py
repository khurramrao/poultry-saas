from datetime import timedelta
from decimal import Decimal
from django.test import TestCase
from django.utils import timezone
from django.contrib.auth import get_user_model
from django.urls import reverse
from api.models.online_shop import OnlinePromotion, OnlineOffer, OnlineDeliveryZone, OnlineOrder
from api.models.egg_pos import EggPOSProduct, EggPOSInventoryLot, EggPOSSupplier
from api.services.online_shop import checkout_order, action_order
from api.models.accounting import JournalEntry

class OnlinePromotionTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.admin = get_user_model().objects.create_superuser(username='promo_test_admin',password='testpass')
        cls.product = EggPOSProduct.objects.create(name='Test honey',sku='PROMO-HONEY',category='honey',default_sale_price=Decimal('1500'))
        supplier = EggPOSSupplier.objects.create(name='Promo supplier')
        EggPOSInventoryLot.objects.create(product=cls.product,supplier=supplier,source_type='purchase',lot_code='PROMO-LOT',quantity_received=20,quantity_remaining=20,unit_cost=Decimal('800'))
        cls.offer = OnlineOffer.objects.create(product=cls.product,pack_size=1,price_per_pack=Decimal('1500'),is_active=True)
        cls.zone = OnlineDeliveryZone.objects.create(name='Promo Lahore',delivery_fee=Decimal('100'),minimum_order=Decimal('1000'),is_active=True)
        cls.promo = OnlinePromotion.objects.create(code='PROMO10',discount_type='percent',discount_value=Decimal('10'),ends_at=timezone.now()+timedelta(days=30),per_customer_limit=1,total_limit=2,budget=Decimal('300'))
    def order(self,phone='03001234567',code='promo10'):
        return checkout_order({str(self.offer.pk):1},account=None,name='Promo Buyer',phone=phone,address='Test address Lahore',zone=self.zone,note='',promo_code=code)
    def test_limit_normalization_cancellation_and_budget(self):
        order=self.order()
        self.assertEqual(order.promo_discount,Decimal('150'))
        self.assertEqual(order.total,Decimal('1450'))
        with self.assertRaises(ValueError): self.order('+923001234567')
        action_order(order.pk,self.admin,'cancel',reason='Test cancellation')
        self.order('+923001234567')
        self.order('03001234568')
        with self.assertRaises(ValueError): self.order('03001234569')
    def test_expiry_and_scope(self):
        self.promo.ends_at=timezone.now()-timedelta(seconds=1); self.promo.save()
        with self.assertRaises(ValueError): self.order()
        self.promo.ends_at=timezone.now()+timedelta(days=1); self.promo.save()
        other=EggPOSProduct.objects.create(name='Other',sku='PROMO-OTHER')
        self.promo.products.add(other)
        with self.assertRaises(ValueError): self.order()
        self.assertFalse(OnlineOrder.objects.exists())
    def test_fee_and_delivery_accounting(self):
        order=self.order()
        order=action_order(order.pk,self.admin,'change_fee',customer_delivery_fee='200',reason='Test fee update')
        self.assertEqual(order.total,Decimal('1550'))
        action_order(order.pk,self.admin,'confirm');action_order(order.pk,self.admin,'pack')
        action_order(order.pk,self.admin,'dispatch',delivery_method='third',rider_name='Courier')
        order=action_order(order.pk,self.admin,'deliver')
        self.assertEqual(order.pos_sale.discount_amount,Decimal('150'))
        self.assertEqual(order.pos_sale.net_total,Decimal('1550'))
        entry=JournalEntry.objects.get(source_key=f'egg_pos:sale:{order.pos_sale_id}')
        self.assertEqual(entry.lines.get(account__code='4000').credit,Decimal('1350'))
        self.assertEqual(entry.lines.get(account__code='4010').credit,Decimal('200'))
        self.assertEqual(action_order(order.pk,self.admin,'deliver').pos_sale_id,order.pos_sale_id)
    def test_checkout_preview_and_confirmation(self):
        self.client.post(reverse('raynoor_cart_update'),{'offer_id':self.offer.pk,'count':1})
        data={'name':'Promo Buyer','phone':'03001234567','address':'Test address Lahore','zone_id':self.zone.pk,'promo_code':'PROMO10'}
        response=self.client.post(reverse('raynoor_checkout'),dict(data,apply_promo='1'))
        self.assertContains(response,'PROMO10 applied')
        self.assertFalse(OnlineOrder.objects.exists())
        response=self.client.post(reverse('raynoor_checkout'),dict(data,quoted_discount='150.00'))
        self.assertEqual(response.status_code,302)
        self.assertEqual(OnlineOrder.objects.get().total,Decimal('1450'))
    def test_fixed_discount_cap_and_budget(self):
        self.promo.discount_type='fixed'; self.promo.discount_value=Decimal('200'); self.promo.maximum_discount=Decimal('125'); self.promo.total_limit=None; self.promo.per_customer_limit=None; self.promo.budget=Decimal('200'); self.promo.save()
        self.assertEqual(self.order().promo_discount,Decimal('125'))
        with self.assertRaisesMessage(ValueError,'discount budget'): self.order()
    def test_daily_limit_resets_but_total_limit_remains(self):
        self.promo.customer_limit_period='daily'; self.promo.save()
        first=self.order()
        with self.assertRaisesMessage(ValueError,'usage limit'): self.order()
        OnlineOrder.objects.filter(pk=first.pk).update(created_at=timezone.now()-timedelta(days=1))
        self.order()
        with self.assertRaisesMessage(ValueError,'redemption limit'): self.order('03001234568')
    def test_expired_campaign_does_not_change_confirmed_order(self):
        order=self.order()
        self.promo.ends_at=timezone.now()-timedelta(seconds=1); self.promo.save()
        action_order(order.pk,self.admin,'confirm')
        order.refresh_from_db()
        self.assertEqual(order.promo_discount,Decimal('150'))
        with self.assertRaisesMessage(ValueError,'expired'): self.order('03001234568')
