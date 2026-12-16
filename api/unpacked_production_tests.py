from decimal import Decimal
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from api.models.egg_pos import EggPOSProduct, EggPOSSupplier, EggPOSInventoryLot
from api.models.retail_packaging import RetailInputMaterial, RetailPackingRun
from api.services.retail_packaging import receive_input, save_recipe_line, pack_finished_goods
from api.services.accounting import normal_account_balance

class UnpackedProductionTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser(username='unpacked-owner', password='test-strong-password')
        self.product = EggPOSProduct.objects.create(name='Unsalted Butter 250g', sku='BUTTER-250', category='ghee', weight_grams=250, is_active=True)
        self.supplier = EggPOSSupplier.objects.create(name='Butter supplier')
        self.butter = RetailInputMaterial.objects.create(code='RM-BUTTER', name='Unsalted Cow Butter', kind='ingredient', unit='g')
        self.today = timezone.localdate().isoformat()
        receive_input(material_id=self.butter.pk, supplier_id=self.supplier.pk, quantity='4772', unit_cost='1.7', payment_method='payable', received_date=self.today, token=uuid4(), user=self.owner)
        save_recipe_line(product_id=self.product.pk, material_id=self.butter.pk, per_unit='250', user=self.owner)

    def post_batch(self, **kwargs):
        return pack_finished_goods(product_id=self.product.pk, quantity=4, packed_date=self.today, token=uuid4(), user=self.owner, **kwargs)

    def test_ingredient_only_requires_confirmation(self):
        with self.assertRaisesMessage(ValueError, 'confirm Produce without packaging'):
            self.post_batch()
        self.assertEqual(self.butter.lots.get().quantity_remaining, Decimal('4772'))
        self.assertFalse(RetailPackingRun.objects.exists())

    def test_unpacked_fifo_and_accounting(self):
        run, created = self.post_batch(allow_unpacked=True, notes='Batch RN-UB-261216-001')
        self.assertTrue(created)
        self.assertEqual(run.total_cost, Decimal('1700'))
        self.assertEqual(run.unit_cost, Decimal('425'))
        self.assertEqual(run.finished_lot.quantity_remaining, 4)
        self.assertEqual(self.butter.lots.get().quantity_remaining, Decimal('3772'))
        self.assertEqual(normal_account_balance('1220'), Decimal('6412.40'))
        self.assertEqual(normal_account_balance('1200'), Decimal('1700'))
        self.assertEqual(normal_account_balance('1210'), Decimal('0'))
        self.assertEqual(run.consumptions.count(), 1)

    def test_packaging_cannot_be_bypassed(self):
        jar = RetailInputMaterial.objects.create(code='JAR', name='Jar', kind='packaging', unit='each')
        save_recipe_line(product_id=self.product.pk, material_id=jar.pk, per_unit='1', user=self.owner)
        with self.assertRaisesMessage(ValueError, 'This recipe includes packaging'):
            self.post_batch(allow_unpacked=True)
        with self.assertRaisesMessage(ValueError, 'Not enough Jar'):
            self.post_batch()
        self.assertFalse(EggPOSInventoryLot.objects.exists())

    def test_ui_confirmation_posts_batch(self):
        self.client.force_login(self.owner)
        url = reverse('egg_pos_packing')
        response = self.client.get(url)
        self.assertContains(response, 'Produce without packaging or label')
        self.assertContains(response, 'data-unpacked="1"')
        response = self.client.post(url, {'action':'packing', 'product_id':self.product.pk, 'quantity':'4', 'packed_date':self.today, 'token':str(uuid4()), 'admin_password':'test-strong-password', 'allow_unpacked':'1'})
        self.assertEqual(response.status_code,302)
        self.assertEqual(RetailPackingRun.objects.get().quantity,4)
