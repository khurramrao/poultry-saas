"""Safety checks for capped jars, FIFO materials, packing conversion and POS accounting."""
from datetime import timedelta
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from api.models.egg_pos import EggPOSSupplier, EggPOSProduct, EggPOSInventoryLot
from api.models.retail_packaging import (
    RetailInputLot, RetailInputMaterial, RetailPackingRecipe, RetailPackingRecipeLine,
    RetailPackingRun, RetailPackingConsumption,
)
from api.services.accounting import normal_account_balance
from api.services.retail_packaging import receive_input, save_recipe_line, pack_finished_goods


class RetailPackagingTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser(username='package_admin', password='example-strong-pass-1', email='owner@local.test')
        self.staff = get_user_model().objects.create_user(username='user', password='example-strong-pass-2')
        self.vendor = EggPOSSupplier.objects.create(name='Sample RayNoor Packaging Vendor')
        self.product = EggPOSProduct.objects.create(name='Honey 500g Test Unit', sku='HONEY-500-TEST', category='honey', weight_grams=500, is_active=True)
        self.jar = RetailInputMaterial.objects.create(code='HNY-JAR-500-CAP', name='500g Glass Jar with Cap', kind='packaging', unit='each')
        self.label = RetailInputMaterial.objects.create(code='HNY-LBL-500', name='Honey Label', kind='packaging', unit='each')
        self.honey = RetailInputMaterial.objects.create(code='BULK-HONEY', name='Bulk Honey', kind='ingredient', unit='g')

    def receipt(self, material, qty, cost, token=None):
        return receive_input(material_id=material.pk, supplier_id=self.vendor.pk,
                             quantity=qty, unit_cost=cost, payment_method='payable',
                             received_date=timezone.localdate().isoformat(), token=token or uuid4(), user=self.owner)

    def add_recipe(self):
        for mat, qty in ((self.jar, '1'), (self.label, '1'), (self.honey, '500')):
            save_recipe_line(product_id=self.product.pk, material_id=mat.pk, per_unit=qty, user=self.owner)

    def test_100_jars_with_caps_one_input_and_30_packed(self):
        self.receipt(self.jar, '100', '60')
        self.receipt(self.label, '100', '3')
        self.receipt(self.honey, '50000', '1.20')
        self.add_recipe()
        self.assertEqual(normal_account_balance('1210'), Decimal('6300.00'))
        self.assertEqual(normal_account_balance('1220'), Decimal('60000.00'))
        self.assertEqual(normal_account_balance('2000'), Decimal('66300.00'))
        self.assertEqual(normal_account_balance('1200'), Decimal('0.00'))
        result, fresh = pack_finished_goods(product_id=self.product.pk, quantity=30, packed_date=timezone.localdate().isoformat(), token=uuid4(), user=self.owner)
        self.assertTrue(fresh)
        self.assertEqual(result.total_cost, Decimal('19890.00'))  # jar 1800 + label 90 + honey 18000
        self.assertEqual(result.unit_cost, Decimal('663.000000'))
        self.assertEqual(result.finished_lot.source_type, 'packing')
        self.assertEqual(result.finished_lot.quantity_remaining, 30)
        from api.services.egg_pos import available_product_stock
        self.assertEqual(available_product_stock(self.product), 30)
        self.jar.refresh_from_db()  # jar count includes cap: one consumed per finished unit
        self.assertEqual(self.jar.lots.get().quantity_remaining, Decimal('70.000'))
        self.assertEqual(self.label.lots.get().quantity_remaining, Decimal('70.000'))
        self.assertEqual(self.honey.lots.get().quantity_remaining, Decimal('35000.000'))
        self.assertEqual(normal_account_balance('1210'), Decimal('4410.00'))
        self.assertEqual(normal_account_balance('1220'), Decimal('42000.00'))
        self.assertEqual(normal_account_balance('1200'), Decimal('19890.00'))
        self.assertEqual(normal_account_balance('2000'), Decimal('66300.00'))
        self.assertEqual(RetailPackingConsumption.objects.filter(run=result).count(), 3)

    def test_fifo_uses_older_material_cost_and_idempotent_token(self):
        self.receipt(self.jar, '10', '50')
        self.receipt(self.jar, '10', '70')
        self.receipt(self.honey, '15000', '1')
        self.add_recipe()
        self.receipt(self.label, '30', '2')
        token = uuid4()
        run, _ = pack_finished_goods(product_id=self.product.pk, quantity=15, packed_date=timezone.localdate().isoformat(), token=token, user=self.owner)
        self.assertEqual(run.total_cost, Decimal('8380.00'))  # 10x50 + 5x70 + 15x2 + 7500x1
        again, fresh = pack_finished_goods(product_id=self.product.pk, quantity=15, packed_date=timezone.localdate().isoformat(), token=token, user=self.owner)
        self.assertFalse(fresh)
        self.assertEqual(again.pk, run.pk)
        self.assertEqual(RetailPackingRun.objects.count(), 1)

    def test_shortage_rolls_back_without_finished_stock(self):
        self.receipt(self.jar, '5', '60')
        self.receipt(self.honey, '5000', '1')
        self.receipt(self.label, '20', '3')
        self.add_recipe()
        with self.assertRaisesMessage(ValueError, 'Not enough'):
            pack_finished_goods(product_id=self.product.pk, quantity=6, packed_date=timezone.localdate().isoformat(), token=uuid4(), user=self.owner)
        self.assertEqual(RetailPackingRun.objects.count(), 0)
        self.assertEqual(EggPOSInventoryLot.objects.count(), 0)
        self.assertEqual(self.jar.lots.get().quantity_remaining, Decimal('5.000'))

    def test_ingredient_required_prevents_phantom_product(self):
        self.receipt(self.jar, '10', '60')
        save_recipe_line(product_id=self.product.pk, material_id=self.jar.pk, per_unit='1', user=self.owner)
        with self.assertRaisesMessage(ValueError, 'Add bulk product contents'):
            pack_finished_goods(product_id=self.product.pk, quantity=2, packed_date=timezone.localdate().isoformat(), token=uuid4(), user=self.owner)
        self.assertEqual(EggPOSInventoryLot.objects.count(), 0)

    def test_cash_payment_rejects_negative_balance(self):
        with self.assertRaisesMessage(ValueError, 'Insufficient company cash/bank balance'):
            receive_input(material_id=self.jar.pk, supplier_id=self.vendor.pk, quantity='10',
                          unit_cost='100', payment_method='cash', received_date=timezone.localdate().isoformat(),
                          token=uuid4(), user=self.owner)
        self.assertEqual(RetailInputLot.objects.count(), 0)

    def test_whole_jar_qty_and_atomic_ui_auth(self):
        with self.assertRaisesMessage(ValueError, 'whole pieces'):
            self.receipt(self.jar, '1.5', '60')
        self.client.force_login(self.staff)
        response = self.client.get(reverse('egg_pos_packing'))
        self.assertEqual(response.status_code, 403)
        self.client.force_login(self.owner)
        response = self.client.get(reverse('egg_pos_packing'))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'ONE packaging item')

    def test_expired_input_cannot_pack(self):
        self.receipt(self.honey, '5000', '1')
        self.receipt(self.label, '10', '2')
        self.add_recipe()
        receive_input(material_id=self.jar.pk, supplier_id=self.vendor.pk, quantity='10', unit_cost='60',
                      payment_method='payable', received_date=(timezone.localdate()-timedelta(days=2)).isoformat(),
                      expiry_date=timezone.localdate()-timedelta(days=1), token=uuid4(), user=self.owner)
        with self.assertRaisesMessage(ValueError, 'Not enough'):
            pack_finished_goods(product_id=self.product.pk, quantity=2, packed_date=timezone.localdate().isoformat(), token=uuid4(), user=self.owner)

    def test_normal_loss_and_shared_honey_fifo(self):
        self.receipt(self.honey, '2000', '3')
        self.receipt(self.jar, '10', '82')
        self.receipt(self.label, '10', '50')
        self.add_recipe()
        save_recipe_line(product_id=self.product.pk, material_id=self.honey.pk, per_unit='250', user=self.owner)
        opts = dict(packed_date=timezone.localdate().isoformat(), user=self.owner)
        run, _ = pack_finished_goods(product_id=self.product.pk, quantity=7, token=uuid4(),
                                     normal_losses={str(self.honey.pk): '54'}, notes='Measured handling loss', **opts)
        self.assertEqual(run.total_cost, Decimal('6336.00'))
        self.assertEqual(self.honey.lots.get().quantity_remaining, Decimal('196.000'))
        self.assertEqual(normal_account_balance('1220'), Decimal('588.00'))
        butter = EggPOSProduct.objects.create(name='Honey butter test', sku='BUTTER-TEST', category='ghee', weight_grams=250, is_active=True)
        base = RetailInputMaterial.objects.create(code='BUTTER-RAW', name='Butter base', kind='ingredient', unit='g')
        self.receipt(base, '150', '2')
        for mat, q in ((self.honey,'100'), (base,'150'), (self.jar,'1'), (self.label,'1')):
            save_recipe_line(product_id=butter.pk, material_id=mat.pk, per_unit=q, user=self.owner)
        run, _ = pack_finished_goods(product_id=butter.pk, quantity=1, token=uuid4(), **opts)
        self.assertEqual(run.total_cost, Decimal('732.00'))
        self.assertEqual(self.honey.lots.get().quantity_remaining, Decimal('96.000'))
        self.receipt(self.honey, '2000', '3.2')
        run, _ = pack_finished_goods(product_id=self.product.pk, quantity=1, token=uuid4(), **opts)
        self.assertEqual(run.total_cost, Decimal('912.80'))
        self.assertEqual(run.consumptions.filter(source_lot__material=self.honey).count(), 2)
