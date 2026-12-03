from decimal import Decimal
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from api.models.egg_pos import EggPOSSupplier
from api.models.retail_packaging import RetailInputMaterial
from api.services.retail_packaging import receive_input, reverse_input_receipt
from api.services.accounting import normal_account_balance, post_entry, line

class MaterialReceiptCorrectionTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_superuser(username='receipt_test_admin', password='Test-pass-123')
        self.vendor = EggPOSSupplier.objects.create(name='Receipt correction vendor')
        self.material = RetailInputMaterial.objects.create(code='TEST-RAW', name='Test raw', kind='ingredient', unit='g')
    def receive(self, **kwargs):
        data = dict(material_id=self.material.pk, supplier_id=self.vendor.pk, quantity='987', unit_cost=None, total_cost='690.90', payment_method='payable', received_date=timezone.localdate(), token=uuid4(), user=self.owner)
        data.update(kwargs)
        return receive_input(**data)[0]
    def test_total_and_reversal(self):
        lot = self.receive()
        self.assertEqual(lot.unit_cost, Decimal('0.700000'))
        self.assertEqual(lot.total_cost, Decimal('690.90'))
        reverse_input_receipt(receipt_id=lot.pk, user=self.owner, reason='Incorrect receipt quantity')
        lot.refresh_from_db()
        self.assertEqual(lot.quantity_remaining, 0)
        self.assertIsNotNone(lot.reversed_at)
        self.assertEqual(normal_account_balance('1220'), 0)
        self.assertEqual(normal_account_balance('2000'), 0)
        with self.assertRaises(ValueError):
            reverse_input_receipt(receipt_id=lot.pk, user=self.owner, reason='Duplicate correction attempt')
    def test_consumed_receipt_blocked(self):
        lot = self.receive()
        lot.quantity_remaining -= 1
        lot.save(update_fields=['quantity_remaining'])
        with self.assertRaises(ValueError):
            reverse_input_receipt(receipt_id=lot.pk, user=self.owner, reason='Incorrect receipt quantity')
    def test_bank_correction(self):
        post_entry(source_key='test-bank-funding', entry_date=timezone.localdate(), lines=[line('1010', debit=1000),line('2000',credit=1000)])
        lot = self.receive(payment_method='bank', quantity='7', total_cost='4.90')
        self.assertEqual(normal_account_balance('1010'), Decimal('995.10'))
        reverse_input_receipt(receipt_id=lot.pk, user=self.owner, reason='Incorrect receipt quantity')
        self.assertEqual(normal_account_balance('1010'), Decimal('1000.00'))
        self.assertEqual(normal_account_balance('1220'), 0)
