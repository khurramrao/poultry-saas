from decimal import Decimal
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from api.models.retail_packaging import RetailInputMaterial


class MaterialDashboardSettingsTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser(username='rn_ui_admin', email='rn-ui@example.test', password='Test-password-123')
        self.client.force_login(self.admin)
        self.material = RetailInputMaterial.objects.create(code='RN-TEST-FLAKES', name='Flakes', kind='ingredient', unit='g')
        self.url = reverse('egg_pos_packing')

    def update(self, **overrides):
        data = {'action': 'material_settings', 'material_id': self.material.pk, 'name': 'Red chilli flakes', 'low_stock_at': '300', 'notes': 'Reorder', 'admin_password': 'Test-password-123'}
        data.update(overrides)
        return self.client.post(self.url, data)

    def test_settings_update(self):
        self.assertEqual(self.update().status_code, 302)
        self.material.refresh_from_db()
        self.assertEqual(self.material.low_stock_at, Decimal('300'))
        self.assertEqual(self.material.name, 'Red chilli flakes')
        self.assertEqual(self.material.code, 'RN-TEST-FLAKES')
        self.assertEqual(self.material.lots.count(), 0)
        self.assertContains(self.client.get(self.url), 'Edit material settings')

    def test_bad_password_and_invalid_threshold(self):
        self.update(admin_password='wrong')
        self.update(low_stock_at='-1')
        self.update(low_stock_at='1.0001')
        self.material.refresh_from_db()
        self.assertEqual(self.material.low_stock_at, Decimal('0'))
