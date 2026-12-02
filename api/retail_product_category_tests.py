from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from api.models.egg_pos import EggPOSProduct, RetailProductCategory

class RetailProductCategoryTests(TestCase):
    def setUp(self):
        self.client.force_login(get_user_model().objects.create_superuser('category_admin', 'category@example.com', 'test-pass'))
        self.url = reverse('egg_pos_products')

    def test_dynamic_category_and_product(self):
        self.assertTrue(RetailProductCategory.objects.filter(code='spices').exists())
        response = self.client.post(self.url, {'action':'add_category','category_name':'Tea'})
        self.assertEqual(response.status_code, 302)
        response = self.client.post(self.url, {'category':'tea','name':'Tea 250g','sku':'TEA-250','weight_grams':'250','default_sale_price':'300'})
        self.assertEqual(response.status_code, 302)
        product = EggPOSProduct.objects.get(sku='TEA-250')
        self.assertEqual(product.get_category_display(), 'Tea')
        self.assertFalse(product.is_egg)
        self.assertContains(self.client.get(self.url, {'category':'tea'}), 'TEA-250')
        category = RetailProductCategory.objects.get(code='tea')
        self.client.post(self.url, {'action':'update_category','category_id':category.pk,'category_name':'Tea'})
        self.assertFalse(RetailProductCategory.objects.get(pk=category.pk).is_active)
        self.assertTrue(EggPOSProduct.objects.filter(pk=product.pk).exists())
        self.client.post(self.url, {'category':'tea','name':'Tea 500g','sku':'TEA-500','weight_grams':'500'})
        self.assertFalse(EggPOSProduct.objects.filter(sku='TEA-500').exists())
