from decimal import Decimal
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone
from django.urls import reverse
from api.models.egg_pos_admin_expense import EggPOSAdminExpense
from api.models.accounting import JournalEntry
from api.models.egg_pos import EggPOSSupplier
from api.models.retail_packaging import RetailInputMaterial
from api.services.accounting import income_statement, normal_account_balance
from api.services.egg_pos_admin_expenses import sync_admin_expense, sync_admin_expense_void
from api.services.retail_packaging import receive_input
from api.services.retail_stock_usage import record_stock_usage, reverse_stock_usage


class CharitableContributionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_superuser(username='charity_test_owner', password='Test-pass-123')
        self.today = timezone.localdate()

    def test_cash_categories_and_drawings(self):
        self.client.force_login(self.user)
        for category, account in [('sadaqah','6400'),('donation','6410'),('zakat','6420'),('personal_sadaqah','3000'),('personal_donation','3000'),('personal_zakat','3000')]:
            response = self.client.post(reverse('egg_pos_admin_expenses'), {'category':category,'amount':'100','expense_date':self.today.isoformat(),'payment_source':'cash','admin_password':'Test-pass-123','request_token':str(uuid4())})
            self.assertEqual(response.status_code,302)
            row = EggPOSAdminExpense.objects.get(category=category)
            journal = JournalEntry.objects.get(source_key=f'egg_pos:admin_expense:{row.pk}')
            self.assertEqual(set(journal.lines.values_list('account__code',flat=True)),{account,'1000'})
        statement = income_statement(self.today,self.today)
        self.assertEqual(statement['charitable_total'], Decimal('300.00'))
        self.assertEqual(statement['expenses'], Decimal('300.00'))
        self.assertEqual(normal_account_balance('3000'),Decimal('-300.00'))
        self.assertEqual(normal_account_balance('1000'),Decimal('-600.00'))

    def test_stock_charity_and_reversal(self):
        material = RetailInputMaterial.objects.create(code='CHARITY-RAW',name='Test honey',kind='ingredient',unit='g')
        supplier = EggPOSSupplier.objects.create(name='Charity test vendor')
        lot = receive_input(material_id=material.pk,supplier_id=supplier.pk,quantity='100',unit_cost='3',payment_method='payable',received_date=self.today,token=uuid4(),user=self.user)[0]
        for purpose in ('donation','personal_zakat'):
            usage = record_stock_usage(stock_type='material',stock_id=material.pk,quantity='10',usage_date=self.today,purpose=purpose,notes='Food contribution test',token=uuid4(),user=self.user)
            self.assertEqual(usage.total_cost,Decimal('30.00'))
        self.assertEqual(income_statement(self.today,self.today)['charitable_total'],Decimal('30.00'))
        self.assertEqual(normal_account_balance('3000'),Decimal('-30.00'))
        lot.refresh_from_db(); self.assertEqual(lot.quantity_remaining,80)
        reverse_stock_usage(usage_id=usage.pk,reason='Incorrect charitable usage entry',user=self.user)
        lot.refresh_from_db(); self.assertEqual(lot.quantity_remaining,90)
        self.assertEqual(normal_account_balance('3000'),Decimal('0.00'))
        self.assertEqual(normal_account_balance('1000'),Decimal('0.00'))
