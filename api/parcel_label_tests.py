"""Parcel label visibility, amounts and existing authorization boundaries."""
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from api.models.egg_pos import EggPOSCustomer, EggPOSSale, EggPOSSalePayment, EggPOSUserAccess
from api.models.online_shop import OnlineDeliveryZone, OnlineOrder


class ParcelLabelTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        users = get_user_model()
        cls.admin = users.objects.create_superuser('parcel-admin', 'parcel@example.test', 'test-password')
        cls.staff = users.objects.create_user('parcel-staff', password='test-password')
        cls.other = users.objects.create_user('parcel-other', password='test-password')
        for user in (cls.staff, cls.other):
            EggPOSUserAccess.objects.create(user=user, can_sell=True, can_manage=False)
        cls.customer = EggPOSCustomer.objects.create(name='Parcel Customer', phone='03001234567', address='House 25, Johar Town, Lahore')
        cls.sale = EggPOSSale.objects.create(sale_number='RNE-PARCEL-TEST', customer=cls.customer, customer_name='Invoice Customer', customer_phone='03007654321', subtotal=Decimal('3000'), discount_amount=Decimal('150'), net_total=Decimal('2850'), created_by=cls.staff)
        cls.zone = OnlineDeliveryZone.objects.create(name='Parcel Lahore', delivery_fee=Decimal('100'), is_active=True)

    def invoice_url(self):
        return reverse('egg_pos_sale_invoice', kwargs={'sale_id': self.sale.pk})

    def order(self, status, sale=None):
        return OnlineOrder.objects.create(order_number='RNWEB-PARCEL-TEST', customer_name='Online Recipient', customer_phone='03111234567', address='Online delivery address, Lahore', zone=self.zone, status=status, subtotal=Decimal('2800'), promo_discount=Decimal('50'), delivery_fee=Decimal('100'), total=Decimal('2850'), pos_sale=sale)

    def test_partial_invoice_uses_invoice_snapshot_and_saved_address(self):
        EggPOSSalePayment.objects.create(sale=self.sale, amount=Decimal('2000'), recorded_by=self.staff)
        self.client.force_login(self.staff)
        page = self.client.get(self.invoice_url())
        self.assertContains(page, 'Print Parcel Label')
        self.assertContains(page, 'data-field="name">Invoice Customer</span>')
        self.assertContains(page, 'data-field="phone">03007654321</span>')
        self.assertContains(page, 'data-field="address">House 25, Johar Town, Lahore</span>')
        self.assertContains(page, 'data-field="total">2850.00</span>')
        self.assertContains(page, 'data-field="due">850.00</span>')
        self.assertEqual(EggPOSSalePayment.objects.filter(sale=self.sale).count(), 1)

    def test_paid_invoice_and_unauthorized_user(self):
        EggPOSSalePayment.objects.create(sale=self.sale, amount=Decimal('2850'), recorded_by=self.staff)
        self.client.force_login(self.staff)
        self.assertContains(self.client.get(self.invoice_url()), 'data-field="due">0.00</span>')
        self.client.force_login(self.other)
        self.assertEqual(self.client.get(self.invoice_url()).status_code, 302)
        self.client.logout()
        self.assertEqual(self.client.get(self.invoice_url()).status_code, 302)

    def test_reversed_invoice_has_no_print_label(self):
        EggPOSSale.objects.filter(pk=self.sale.pk).update(is_reversed=True)
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(self.invoice_url()), 'data-parcel-open')

    def test_confirmed_online_order_uses_final_cod_and_delivery_address(self):
        order = self.order(OnlineOrder.CONFIRMED)
        url = reverse('raynoor_admin_order_detail', kwargs={'order_id': order.pk})
        self.client.force_login(self.admin)
        page = self.client.get(url)
        self.assertContains(page, 'data-field="kind">cod</span>')
        self.assertContains(page, 'data-field="due">2850.00</span>')
        self.assertContains(page, 'data-field="address">Online delivery address, Lahore</span>')
        order.refresh_from_db()
        self.assertIsNone(order.pos_sale_id)
        self.client.force_login(self.staff)
        self.assertEqual(self.client.get(url).status_code, 404)

    def test_cancelled_order_has_no_print_label(self):
        order = self.order(OnlineOrder.CANCELLED)
        self.client.force_login(self.admin)
        self.assertNotContains(self.client.get(reverse('raynoor_admin_order_detail', kwargs={'order_id': order.pk})), 'data-parcel-open')

    def test_delivered_invoice_marks_no_second_cod_collection(self):
        self.order(OnlineOrder.DELIVERED, self.sale)
        self.client.force_login(self.admin)
        page = self.client.get(self.invoice_url())
        self.assertContains(page, 'data-field="kind">delivered</span>')
        self.assertContains(page, 'data-field="address">Online delivery address, Lahore</span>')
        self.assertContains(page, 'data-field="name">Online Recipient</span>')
        self.assertContains(page, 'DO NOT COLLECT AGAIN')
        self.assertFalse(self.sale.payments.exists())
