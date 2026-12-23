from decimal import Decimal
from uuid import uuid4
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone
from api.models.accounting import JournalEntry
from api.models.egg_pos import EggPOSProduct, EggPOSSupplier
from api.models.retail_packaging import RetailInputMaterial
from api.services.accounting import normal_account_balance
from api.services.retail_packaging import receive_input, save_recipe_line, pack_finished_goods, reverse_packing_run

class PackingReversalTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser(username='packing-owner', password='test-strong-password')
        self.product = EggPOSProduct.objects.create(name='Unsalted Butter 250g', sku='BUT-UNS-250', category='ghee', weight_grams=250)
        self.butter = RetailInputMaterial.objects.create(code='RM-BUTTER', name='Unsalted Cow Butter', kind='ingredient', unit='g')
        self.supplier = EggPOSSupplier.objects.create(name='Butter supplier')
        self.today = timezone.localdate().isoformat()
        receive_input(material_id=self.butter.pk, supplier_id=self.supplier.pk, quantity='1500', unit_cost='1.7', payment_method='payable', received_date=self.today, token=uuid4(), user=self.owner)
        save_recipe_line(product_id=self.product.pk, material_id=self.butter.pk, per_unit='250', user=self.owner)
        self.original = self.pack(4)
        self.duplicate = self.pack(2)

    def pack(self, qty):
        return pack_finished_goods(product_id=self.product.pk, quantity=qty, packed_date=self.today, token=uuid4(), user=self.owner, allow_unpacked=True)[0]

    def reverse(self):
        return reverse_packing_run(run_id=self.duplicate.pk, user=self.owner, reason='Duplicate production entered accidentally')

    def test_exact_reversal_and_future_fifo(self):
        self.reverse()
        self.duplicate.finished_lot.refresh_from_db()
        self.original.finished_lot.refresh_from_db()
        self.assertEqual(self.duplicate.finished_lot.quantity_remaining, 0)
        self.assertEqual(self.original.finished_lot.quantity_remaining, 4)
        self.assertEqual(self.butter.lots.get().quantity_remaining, Decimal('500'))
        self.assertEqual(normal_account_balance('1220'), Decimal('850'))
        self.assertEqual(normal_account_balance('1200'), Decimal('1700'))
        journal = JournalEntry.objects.get(source_key=f'rn:packing_run_reverse:{self.duplicate.pk}')
        self.assertEqual(journal.total_debit, Decimal('850'))
        self.assertEqual(journal.entry_date, self.duplicate.packed_date)
        self.assertEqual(self.duplicate.consumptions.count(), 1)
        with self.assertRaisesMessage(ValueError,'already reversed'):
            self.reverse()
        new = self.pack(2)
        self.assertEqual(new.total_cost, Decimal('850'))
        self.assertEqual(self.butter.lots.get().quantity_remaining, Decimal('0'))
        self.assertEqual(normal_account_balance('1220'), Decimal('0'))

    def test_partly_used_cannot_reverse(self):
        lot = self.duplicate.finished_lot
        lot.quantity_remaining = 1
        lot.save(update_fields=['quantity_remaining'])
        with self.assertRaisesMessage(ValueError,'not entirely unused'):
            self.reverse()
        self.assertEqual(self.butter.lots.get().quantity_remaining, 0)
        self.assertFalse(JournalEntry.objects.filter(source_type='rn_packing_run_reverse').exists())

    @patch('api.services.online_shop.reserved_quantity', return_value=5)
    def test_reserved_stock_cannot_reverse(self, mock):
        with self.assertRaisesMessage(ValueError,'reserved'):
            self.reverse()

    def test_ui_requires_password_and_shows_reversed(self):
        self.client.force_login(self.owner)
        url = reverse('egg_pos_packing')
        payload = {'action':'reverse_packing','run_id':self.duplicate.pk,'reason':'Duplicate production entered accidentally'}
        self.assertContains(self.client.get(url), 'Reverse duplicate batch')
        self.client.post(url,{**payload, 'admin_password':'wrong'})
        self.assertFalse(JournalEntry.objects.filter(source_type='rn_packing_run_reverse').exists())
        response = self.client.post(url,{**payload, 'admin_password':'test-strong-password'}, follow=True)
        self.assertContains(response,'Reversed duplicate batch')
        self.assertContains(response,'Production correction #')
        self.assertEqual(self.butter.lots.get().quantity_remaining, Decimal('500'))
