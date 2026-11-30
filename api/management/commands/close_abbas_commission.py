from decimal import Decimal
from django.contrib.auth import get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import transaction
from django.utils import timezone
from api.models.egg_pos import EggPOSCommissionAdvancePayment, EggPOSCommissionPeriod
from api.models.egg_pos_payroll import EggPOSSalaryAdvance
from api.services.egg_pos_commission_advances import commission_account_summary
from api.services.egg_pos_payroll import sync_salary_advance, apply_salary_advances_locked

class Command(BaseCommand):
    help = 'Close Abbas commission and reclassify exactly Rs 902.26; dry run unless --apply.'

    def add_arguments(self, parser):
        parser.add_argument('--admin', required=True, help='Existing superuser username for audit attribution')
        parser.add_argument('--apply', action='store_true')

    @transaction.atomic
    def handle(self, *args, **options):
        User = get_user_model()
        try:
            employee = User.objects.select_for_update().get(username='abbas', is_active=True)
            admin = User.objects.get(username=options['admin'], is_superuser=True, is_active=True)
        except User.DoesNotExist:
            raise CommandError('Active abbas user or named active superuser not found.')
        prior = EggPOSSalaryAdvance.objects.filter(employee=employee, payment_source='transfer').first()
        if prior:
            self.stdout.write(f'Already closed: transfer #{prior.pk}, Rs {prior.amount}. No change.')
            return
        expected = Decimal('902.26')
        periods = list(EggPOSCommissionPeriod.objects.select_for_update().filter(salesperson=employee))
        payments = list(EggPOSCommissionAdvancePayment.objects.select_for_update().filter(salesperson=employee).order_by('payment_date','pk'))
        summary = commission_account_summary(employee)
        available = sum((p.advance_remaining for p in payments), Decimal('0.00'))
        if (any(p.balance_due != 0 for p in periods) or summary['posted_due'] != 0 or summary['posted_liability_gl'] != 0 or summary['advance_balance'] != expected or summary['advance_asset_gl'] != expected or available != expected):
            raise CommandError(f'Balances do not reconcile to Rs 902.26 and zero payable. No changes. Summary: {summary}; available records: {available}')
        self.stdout.write('Verified: commission payable zero; available advance Rs 902.26. Unposted commission will be closed without earning additional commission.')
        if not options['apply']:
            self.stdout.write('Dry run only. Repeat with --apply after approval.')
            return
        for payment in payments:
            remaining = payment.advance_remaining
            if remaining:
                payment.transferred_to_salary += remaining
                payment.save(update_fields=['transferred_to_salary'])
        advance = EggPOSSalaryAdvance.objects.create(employee=employee, paid_on=timezone.localdate(), amount=expected, payment_source='transfer', reference='ABBAS-COMMISSION-CLOSE', notes='Authorized closure of unposted commission; existing advance reclassified, no cash paid.', recorded_by=admin)
        sync_salary_advance(advance)
        apply_salary_advances_locked(employee.pk)
        after = commission_account_summary(employee)
        if after['advance_balance'] != 0 or after['advance_asset_gl'] != 0 or after['posted_due'] != 0:
            raise CommandError('Post-transfer reconciliation failed; all changes rolled back.')
        self.stdout.write(self.style.SUCCESS(f'Closed commission and transferred Rs 902.26 to salary advance #{advance.pk}. No cash payment.'))
