import json
import os
from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from api.models.egg_pos import EggPOSProduct, EggPOSInventoryLot, EggPOSSupplier
from api.models.online_shop import OnlineOffer, OnlineDeliveryZone, OnlineOrder, OnlinePromotion
from api.models.meta_conversion import MetaPurchaseEvent
from api.services.meta_capi import dispatch

ENV = {'RAYNOOR_META_PIXEL_ID':'29474525725547670', 'RAYNOOR_META_ACCESS_TOKEN':'mock-token-never-sent'}

@patch.dict(os.environ, ENV)
class MetaCAPITests(TestCase):
    @classmethod
    def setUpTestData(cls):
        product=EggPOSProduct.objects.create(name='Test honey',sku='CAPI-HONEY',category='honey')
        supplier=EggPOSSupplier.objects.create(name='CAPI supplier')
        EggPOSInventoryLot.objects.create(product=product,supplier=supplier,source_type='purchase',lot_code='CAPI-LOT',quantity_received=30,quantity_remaining=30,unit_cost=Decimal('700'))
        cls.offer=OnlineOffer.objects.create(product=product,pack_size=1,price_per_pack=Decimal('1250'),is_active=True)
        cls.zone=OnlineDeliveryZone.objects.create(name='CAPI Lahore',delivery_fee=Decimal('300'),minimum_order=0,is_active=True)
        cls.flash=OnlinePromotion.objects.create(code='CAPI15',is_flash=True,discount_type='percent',discount_value=15,ends_at=timezone.now()+timedelta(hours=8),per_customer_limit=None)
        cls.flash.products.add(product)

    def submit(self, consent='yes', browser_id=True, server_consent=True, **extra):
        self.client.cookies['rn_marketing_consent']=consent
        if server_consent:
            self.client.cookies['rn_meta_server_consent']=consent
        if browser_id:
            self.client.cookies['_fbp']='fb.1.1760000000000.123456789'
        self.client.post(reverse('raynoor_cart_update'),{'offer_id':self.offer.pk,'count':2},REMOTE_ADDR='192.0.2.17')
        data={'name':'Private Buyer','phone':'03001234567','address':'Private street Lahore','zone_id':self.zone.pk,'quoted_flash_code':'CAPI15','quoted_flash_discount':'375.00'}
        data.update(extra)
        return self.client.post(reverse('raynoor_checkout'),data,secure=True,HTTP_HOST='raynoororganics.com',HTTP_USER_AGENT='Test Browser/1.0',REMOTE_ADDR='192.0.2.17')

    @patch('api.services.meta_capi.post_event',return_value=True)
    def test_shared_id_discount_and_privacy(self, send):
        with self.captureOnCommitCallbacks(execute=True):
            response=self.submit()
        self.assertEqual(response.status_code,302)
        order=OnlineOrder.objects.get(); event=MetaPurchaseEvent.objects.get()
        self.assertEqual(order.total,Decimal('2425.00'))
        self.assertEqual(event.status,'sent'); self.assertEqual(event.payload,{})
        dataset,token,payload=send.call_args.args
        receipt=self.client.session['rn_meta_receipt']['payload']
        self.assertEqual(payload['event_id'],receipt['event_id'])
        self.assertEqual(payload['custom_data'],receipt['params'])
        self.assertEqual(payload['custom_data']['value'],2125.0)
        self.assertEqual(payload['custom_data']['num_items'],2)
        self.assertEqual(payload['action_source'],'website')
        self.assertEqual(payload['event_name'],'Purchase')
        self.assertEqual(dataset,ENV['RAYNOOR_META_PIXEL_ID'])
        text=json.dumps(payload)
        for value in (order.token,order.customer_name,order.customer_phone,order.address,ENV['RAYNOOR_META_ACCESS_TOKEN']):
            self.assertNotIn(value,text)
        self.assertEqual(dispatch(event.pk),'skipped'); self.assertEqual(send.call_count,1)

    @patch('api.services.meta_capi.post_event')
    def test_rejected_consent(self,send):
        with self.captureOnCommitCallbacks(execute=True): self.submit(consent='no')
        self.assertEqual(OnlineOrder.objects.count(),1)
        self.assertFalse(MetaPurchaseEvent.objects.exists()); send.assert_not_called()

    @patch('api.services.meta_capi.post_event')
    def test_missing_browser_identifier(self,send):
        with self.captureOnCommitCallbacks(execute=True): self.submit(browser_id=False)
        self.assertEqual(OnlineOrder.objects.count(),1)
        self.assertFalse(MetaPurchaseEvent.objects.exists()); send.assert_not_called()

    @patch('api.services.meta_capi.post_event',side_effect=OSError('private failure'))
    def test_failure_does_not_block_order_and_retry(self,send):
        with self.captureOnCommitCallbacks(execute=True): response=self.submit()
        self.assertEqual(response.status_code,302)
        event=MetaPurchaseEvent.objects.get(); self.assertEqual(event.status,'pending'); self.assertEqual(event.attempts,1)
        self.assertEqual(event.last_error,'network or response error')
        MetaPurchaseEvent.objects.filter(pk=event.pk).update(next_attempt_at=timezone.now()-timedelta(seconds=1))
        send.side_effect=None; send.return_value=True
        self.assertEqual(dispatch(event.pk),'sent')
        event.refresh_from_db(); self.assertEqual(event.payload,{})
        self.assertEqual(send.call_args_list[0].args[2]['event_id'],send.call_args_list[1].args[2]['event_id'])

    @patch('api.services.meta_capi.post_event',return_value=True)
    def test_expired_and_changed_dataset(self,send):
        self.submit()
        event=MetaPurchaseEvent.objects.get()
        with patch.dict(os.environ,{'RAYNOOR_META_PIXEL_ID':'123456789012345'}): self.assertEqual(dispatch(event.pk),'skipped')
        MetaPurchaseEvent.objects.filter(pk=event.pk).update(created_at=timezone.now()-timedelta(hours=2))
        self.assertEqual(dispatch(event.pk),'expired'); event.refresh_from_db(); self.assertEqual(event.payload,{})
        send.assert_not_called()

    @patch('api.services.meta_capi.post_event')
    def test_token_absent_browser_purchase_remains(self,send):
        with patch.dict(os.environ,{'RAYNOOR_META_ACCESS_TOKEN':''}): self.submit()
        self.assertEqual(self.client.session['rn_meta_receipt']['payload']['params']['value'],2125.0)
        self.assertFalse(MetaPurchaseEvent.objects.exists()); send.assert_not_called()

    @patch('api.services.meta_capi.post_event')
    def test_legacy_browser_consent_not_server_consent(self,send):
        with self.captureOnCommitCallbacks(execute=True): self.submit(server_consent=False)
        self.assertEqual(OnlineOrder.objects.count(),1)
        self.assertFalse(MetaPurchaseEvent.objects.exists()); send.assert_not_called()

    @patch('api.services.meta_capi.post_event',return_value=True)
    def test_coupon_discount(self,send):
        OnlinePromotion.objects.create(code='CAPIVIP',discount_type='percent',discount_value=10,ends_at=timezone.now()+timedelta(hours=1),per_customer_limit=None)
        with self.captureOnCommitCallbacks(execute=True):
            response=self.submit(promo_code='CAPIVIP',quoted_discount='250.00',quoted_flash_code='',quoted_flash_discount='')
        self.assertEqual(response.status_code,302)
        self.assertEqual(send.call_args.args[2]['custom_data']['value'],2250.0)
