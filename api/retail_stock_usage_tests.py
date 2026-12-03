from datetime import timedelta
from decimal import Decimal
from uuid import uuid4
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from api.models.accounting import JournalEntry
from api.models.egg_pos import EggPOSSupplier, EggPOSProduct, EggPOSInventoryLot
from api.models.retail_packaging import RetailInputMaterial, RetailStockUsage
from api.services.accounting import normal_account_balance, income_statement
from api.services.retail_packaging import receive_input, save_recipe_line, pack_finished_goods, reverse_input_receipt
from api.services.retail_stock_usage import record_stock_usage, reverse_stock_usage


class RetailStockUsageTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser(username='rn_usage_admin', email='rn-usage@example.test', password='Usage-test-123')
        self.vendor = EggPOSSupplier.objects.create(name='Stock usage vendor')
        self.today = timezone.localdate()
        self.flakes = RetailInputMaterial.objects.create(code='TEST-FLAKES', name='Flakes', kind='ingredient', unit='g')
        self.powder = RetailInputMaterial.objects.create(code='TEST-POWDER', name='Powder', kind='ingredient', unit='g')
        self.pouch = RetailInputMaterial.objects.create(code='TEST-POUCH', name='Pouch', kind='packaging', unit='each')

    def receipt(self, material, qty, cost, **extra):
        kwargs = dict(material_id=material.pk, supplier_id=self.vendor.pk, quantity=qty, unit_cost=cost,
            payment_method='payable', received_date=self.today, token=uuid4(), user=self.owner)
        kwargs.update(extra)
        return receive_input(**kwargs)[0]

    def use(self, item, quantity, **extra):
        kwargs = dict(stock_type='material', stock_id=item.pk, quantity=quantity, usage_date=self.today,
            purpose='sampling', notes='Samples distributed to customers', token=uuid4(), user=self.owner)
        kwargs.update(extra)
        return record_stock_usage(**kwargs)

    def test_chilli_leftovers_and_income_statement(self):
        first = self.receipt(self.flakes, '87', '0.65')
        second = self.receipt(self.powder, '181', '0.645004')
        a = self.use(self.flakes,'87')
        b = self.use(self.powder,'181')
        self.assertEqual(a.total_cost, Decimal('56.55'))
        self.assertEqual(b.total_cost, Decimal('116.75'))
        first.refresh_from_db(); second.refresh_from_db()
        self.assertEqual(first.quantity_remaining,0)
        self.assertEqual(second.quantity_remaining,0)
        self.assertEqual(normal_account_balance('1220'),0)
        self.assertEqual(normal_account_balance('6366'),Decimal('173.30'))
        self.assertEqual(normal_account_balance('2000'),Decimal('173.30'))
        self.assertEqual(normal_account_balance('1000'),0)
        self.assertEqual(normal_account_balance('1010'),0)
        self.assertEqual(income_statement(self.today,self.today)['expenses'],Decimal('173.30'))
        reverse_stock_usage(usage_id=a.pk, user=self.owner, reason='Wrong sampling quantity recorded')
        first.refresh_from_db(); a.refresh_from_db()
        self.assertEqual(first.quantity_remaining,87)
        self.assertEqual(normal_account_balance('6366'),Decimal('116.75'))
        self.assertEqual(normal_account_balance('1220'),Decimal('56.55'))
        self.assertTrue(a.reversed_at)
        with self.assertRaises(ValueError):
            reverse_stock_usage(usage_id=a.pk,user=self.owner,reason='Duplicate correction attempt')

    def test_fifo_partial_duplicate_and_shortage(self):
        old = self.receipt(self.flakes,'50','0.60',received_date=self.today-timedelta(days=1))
        new = self.receipt(self.flakes,'50','0.80')
        token = uuid4()
        result = self.use(self.flakes,'70',token=token)
        self.assertEqual(result.total_cost,Decimal('46.00'))
        self.assertEqual(result.allocations.count(),2)
        with self.assertRaises(ValueError):
            self.use(self.flakes,'70',token=token)
        with self.assertRaises(ValueError):
            self.use(self.flakes,'31')
        old.refresh_from_db();new.refresh_from_db()
        self.assertEqual(old.quantity_remaining,0)
        self.assertEqual(new.quantity_remaining,30)
        self.assertEqual(RetailStockUsage.objects.count(),1)
        self.assertEqual(normal_account_balance('1220'),Decimal('24.00'))
        self.assertEqual(JournalEntry.objects.filter(source_type='rn_stock_usage').count(),1)
        with self.assertRaises(ValueError):
            reverse_input_receipt(receipt_id=old.pk,user=self.owner,reason='Incorrect original receipt')

    def test_rounding_final_raw_depletion(self):
        self.receipt(self.flakes,'3','0.333333')
        for _ in range(3):
            self.use(self.flakes,'1')
        self.assertEqual(normal_account_balance('1220'),0)
        self.assertEqual(normal_account_balance('6366'),Decimal('1.00'))

    def test_expiry_and_purpose(self):
        lot = self.receipt(self.flakes,'10','2',received_date=self.today-timedelta(days=2),expiry_date=self.today-timedelta(days=1))
        with self.assertRaises(ValueError):
            self.use(self.flakes,'2')
        self.use(self.flakes,'10',purpose='expired')
        lot.refresh_from_db()
        self.assertEqual(lot.quantity_remaining,0)
        self.assertEqual(normal_account_balance('6150'),Decimal('20.00'))
        self.assertEqual(normal_account_balance('6366'),0)
        self.receipt(self.powder,'10','2')
        self.use(self.powder,'2',purpose='drawings')
        self.assertEqual(normal_account_balance('3000'),Decimal('-4.00'))

    def test_packed_product_and_online_reservation(self):
        product = EggPOSProduct.objects.create(name='Test chilli flakes pouch',sku='TEST-FLAKES-PACK',category='spices',weight_grams=150)
        self.receipt(self.flakes,'300','0.65')
        self.receipt(self.pouch,'2','28.50')
        for m,qty in ((self.flakes,'150'),(self.pouch,'1')):
            save_recipe_line(product_id=product.pk,material_id=m.pk,per_unit=qty,user=self.owner)
        run,_ = pack_finished_goods(product_id=product.pk,quantity=2,packed_date=self.today,token=uuid4(),user=self.owner)
        with patch('api.services.online_shop.reserved_quantity',return_value=2):
            with self.assertRaisesMessage(ValueError,'reserved'):
                self.use(product,'1',stock_type='finished')
        usage = self.use(product,'1',stock_type='finished')
        self.assertEqual(usage.total_cost,Decimal('126.00'))
        run.finished_lot.refresh_from_db()
        self.assertEqual(run.finished_lot.quantity_remaining,1)
        self.assertEqual(normal_account_balance('1200'),Decimal('126.00'))
        reverse_stock_usage(usage_id=usage.pk,user=self.owner,reason='Wrong sample entry correction')
        run.finished_lot.refresh_from_db()
        self.assertEqual(run.finished_lot.quantity_remaining,2)
        self.assertEqual(normal_account_balance('1200'),Decimal('252.00'))

    def test_dashboard_requires_admin_password(self):
        self.receipt(self.flakes,'87','0.65')
        self.client.force_login(self.owner)
        url = reverse('egg_pos_packing')
        self.assertContains(self.client.get(url),'Stock Usage &amp; Adjustments')
        payload = {'action':'stock_usage','stock_key':f'material:{self.flakes.pk}','quantity':'87',
            'purpose':'sampling','usage_date':self.today.isoformat(),'usage_notes':'Samples','token':str(uuid4()),'admin_password':'wrong'}
        self.client.post(url,payload)
        self.assertEqual(RetailStockUsage.objects.count(),0)
        payload['admin_password']='Usage-test-123'
        self.client.post(url,payload)
        self.assertEqual(RetailStockUsage.objects.count(),1)
