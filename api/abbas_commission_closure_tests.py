from datetime import date
from decimal import Decimal as D
from io import StringIO
from uuid import uuid4
from unittest.mock import patch
from django.contrib.auth import get_user_model
from django.core.management import call_command, CommandError
from django.test import TestCase
from django.utils import timezone
from api.models.egg_pos import EggPOSCommissionPeriod, EggPOSUserAccess
from api.models.egg_pos_payroll import EggPOSSalaryAdvance, EggPOSSalaryPlan
from api.services.accounting import normal_account_balance
from api.services.egg_pos_accounting import sync_commission_period
from api.services.egg_pos_commission_advances import record_commission_cash_payment, commission_account_summary
from api.services.egg_pos_payroll import verify_commission_transition, post_salary, rebuild_staff_payroll

class AbbasClosureTests(TestCase):
    def setUp(self):
        U = get_user_model()
        self.admin = U.objects.create_superuser(username='closure_admin', password='test-password')
        self.staff = U.objects.create_user(username='abbas')
        EggPOSUserAccess.objects.create(user=self.staff, can_sell=True, is_active=True, commission_percent=D('25'))
        period = EggPOSCommissionPeriod.objects.create(salesperson=self.staff, period_start=date(2026,10,21), period_end=date(2026,10,27), commission_amount=D('100'), commission_percent=D('25'), posted_by=self.admin)
        sync_commission_period(period)
        self.payment, _, _ = record_commission_cash_payment(salesperson_id=self.staff.pk, amount=D('1002'), payment_date=date(2026,10,28), payment_method='cash', reference='', notes='', recorded_by=self.admin, request_token=str(uuid4()))

    def close(self, apply=False):
        call_command('close_abbas_commission', admin=self.admin.username, apply=apply, stdout=StringIO())

    def balance(self, code):
        return normal_account_balance(code, party_type='user', party_id=self.staff.pk)

    def test_transfer_and_payroll(self):
        cash = normal_account_balance('1000')
        self.close()
        self.assertFalse(EggPOSSalaryAdvance.objects.exists())
        with patch('api.management.commands.close_abbas_commission.timezone.localdate', return_value=date(2026,11,30)):
            self.close(True)
            self.close(True)
        self.assertEqual(EggPOSSalaryAdvance.objects.count(), 1)
        self.payment.refresh_from_db()
        self.assertEqual(self.payment.advance_remaining, D('0'))
        self.assertEqual(self.payment.amount, D('1002'))
        self.assertEqual(self.balance('1150'), D('0'))
        self.assertEqual(self.balance('1310'), D('902'))
        self.assertEqual(normal_account_balance('1000'), cash)
        self.assertEqual(commission_account_summary(self.staff)['advance_balance'], D('0'))
        rebuild_staff_payroll()
        self.assertEqual(normal_account_balance('1000'), cash)
        self.assertEqual(self.balance('1310'), D('902'))
        nov = date(2026,11,1)
        self.assertEqual(verify_commission_transition(self.staff.pk, nov, D('20000'), D('0')), [])
        EggPOSSalaryPlan.objects.create(employee=self.staff, effective_month=nov, monthly_salary=D('20000'), created_by=self.admin)
        with patch('api.services.egg_pos_payroll.timezone.localdate', return_value=date(2026,12,1)):
            payroll = post_salary(self.staff.pk, nov, self.admin)
        self.assertEqual(payroll.balance_due, D('19098'))
        self.assertEqual(self.balance('1310'), D('0'))
        self.assertEqual(normal_account_balance('1000'), cash)
        with self.assertRaisesMessage(ValueError, 'Commission is closed'):
            record_commission_cash_payment(salesperson_id=self.staff.pk, amount=D('1'), payment_date=date(2026,11,30), payment_method='cash', reference='', notes='', recorded_by=self.admin, request_token=str(uuid4()))

    def test_mismatch_rolls_back(self):
        record_commission_cash_payment(salesperson_id=self.staff.pk, amount=D('1'), payment_date=date(2026,10,28), payment_method='cash', reference='', notes='', recorded_by=self.admin, request_token=str(uuid4()))
        with self.assertRaises(CommandError):
            self.close(True)
        self.assertFalse(EggPOSSalaryAdvance.objects.exists())
        self.assertEqual(self.balance('1150'), D('903'))
