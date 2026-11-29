"""RayNoor: packaging selected on product form; reusable jar-with-cap inventory."""
from decimal import Decimal
from uuid import uuid4

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from api.models.egg_pos import EggPOSProduct, EggPOSSupplier
from api.models.retail_packaging import RetailInputMaterial, RetailPackingRecipe, RetailPackingRecipeLine
from api.services.retail_packaging import (
    pack_finished_goods, receive_input, save_recipe_line, set_product_container, set_product_packaging,
)


class ProductJarSelectionTests(TestCase):
    def setUp(self):
        self.admin = get_user_model().objects.create_superuser('packing_admin', 'admin@local.test', 'test-password-123')
        self.client.force_login(self.admin)
        self.jar = RetailInputMaterial.objects.create(code='JAR-500-CAP', name='Honey 500g Jar with Cap', kind='packaging', unit='each')
        self.pouch = RetailInputMaterial.objects.create(code='POUCH-250', name='Spice Pouch 250g', kind='packaging', unit='each')
        self.labels = [RetailInputMaterial.objects.create(
            code=f'HNY-LABEL-{i}', name=f'Honey Flavour {i} Label', kind='packaging',
            packaging_role='label', unit='each') for i in range(4)]
        self.bulk = RetailInputMaterial.objects.create(code='BULK-HONEY-TEST', name='Bulk Honey', kind='ingredient', unit='g')
        self.supplier = EggPOSSupplier.objects.create(name='Packing Supplier for Tests')

    def create_honey(self, name, sku, container_id, label_id=None):
        return self.client.post(reverse('egg_pos_products'), {
            'category': 'honey', 'name': name, 'sku': sku, 'weight_grams': '500',
            'default_sale_price': '1000', 'low_stock_eggs': '5',
            'container_material_id': str(container_id),
            'label_material_id': str(label_id) if label_id else '',
        })

    def test_four_flavours_can_share_one_cap_included_jar(self):
        for i, flavour in enumerate(('Clover', 'Orange', 'Blackseed', 'Acacia')):
            result = self.create_honey(f'Honey {flavour} 500g', f'HONEY-{flavour.upper()}', self.jar.pk, self.labels[i].pk)
            self.assertEqual(result.status_code, 302)
        products = EggPOSProduct.objects.filter(category='honey', sku__startswith='HONEY-')
        self.assertEqual(products.count(), 4)
        self.assertEqual(RetailPackingRecipeLine.objects.filter(material=self.jar).count(), 4)
        self.assertEqual(RetailPackingRecipeLine.objects.filter(material=self.jar, qty_per_unit=Decimal('1')).count(), 4)
        self.assertEqual(RetailPackingRecipeLine.objects.filter(material__packaging_role='label').count(), 4)
        self.assertFalse(self.jar.lots.exists(), 'Selecting jars must not create or deduct stock.')

        today = timezone.localdate().isoformat()
        receive_input(material_id=self.jar.pk, supplier_id=self.supplier.pk,
                      quantity='100', unit_cost='60', payment_method='payable',
                      received_date=today, token=uuid4(), user=self.admin)
        receive_input(material_id=self.bulk.pk, supplier_id=self.supplier.pk,
                      quantity='50000', unit_cost='1.2', payment_method='payable',
                      received_date=today, token=uuid4(), user=self.admin)
        for label in self.labels:
            receive_input(material_id=label.pk, supplier_id=self.supplier.pk,
                          quantity='20', unit_cost='3', payment_method='payable',
                          received_date=today, token=uuid4(), user=self.admin)
        for product in products:
            save_recipe_line(product_id=product.pk, material_id=self.bulk.pk,
                             per_unit='500', user=self.admin)
            pack_finished_goods(product_id=product.pk, quantity=5,
                                packed_date=today, token=uuid4(), user=self.admin)
        self.assertEqual(self.jar.lots.get().quantity_remaining, Decimal('80'))
        self.assertEqual(self.bulk.lots.get().quantity_remaining, Decimal('40000'))
        for label in self.labels:
            self.assertEqual(label.lots.get().quantity_remaining, Decimal('15'))
        # 20 units packed, each Rs 60 jar + Rs 3 label + Rs 600 bulk ingredient.
        self.assertEqual(sum((p.packing_runs.get().total_cost for p in products), Decimal('0')), Decimal('13260.00'))

    def test_existing_product_can_set_and_switch_primary_jar(self):
        product = EggPOSProduct.objects.create(name='Honey 500g Existing', sku='HONEY-EXIST', category='honey', weight_grams=500)
        for material in (self.jar, self.pouch):
            response = self.client.post(reverse('egg_pos_products'), {
                'action': 'set_container', 'product_id': product.pk,
                'container_material_id': material.pk,
            })
            self.assertEqual(response.status_code, 302)
            recipe = RetailPackingRecipe.objects.get(product=product)
            self.assertEqual(recipe.primary_packaging_material_id, material.pk)
        self.assertFalse(RetailPackingRecipeLine.objects.filter(recipe=recipe, material=self.jar).exists())
        self.assertEqual(RetailPackingRecipeLine.objects.get(recipe=recipe, material=self.pouch).qty_per_unit, Decimal('1'))
        response = self.client.post(reverse('egg_pos_products'), {
            'action': 'set_container', 'product_id': product.pk, 'container_material_id': '',
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(RetailPackingRecipeLine.objects.filter(recipe=recipe, material=self.pouch).exists())

    def test_bulk_material_cannot_be_selected_as_container(self):
        response = self.create_honey('Honey Bad Package', 'HONEY-BAD', self.bulk.pk)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(EggPOSProduct.objects.filter(sku='HONEY-BAD').exists(),
                         'Product and package selection must be saved atomically.')

    def test_unpacked_supplier_ghee_does_not_consume_jars(self):
        response = self.client.post(reverse('egg_pos_products'), {
            'category': 'ghee', 'name': 'Supplier Sealed Ghee 500g',
            'sku': 'GHEE-SEALED-500', 'weight_grams': '500',
            'default_sale_price': '1699', 'low_stock_eggs': '5', 'container_material_id': '',
        })
        self.assertEqual(response.status_code, 302)
        self.assertFalse(RetailPackingRecipe.objects.filter(product__sku='GHEE-SEALED-500').exists())

    def test_simplified_pages_render_without_extra_recipe_jar_choice(self):
        self.create_honey('Honey Shared Jar', 'HONEY-SHARED-JAR', self.jar.pk)
        product_page = self.client.get(reverse('egg_pos_products'))
        self.assertEqual(product_page.status_code, 200)
        self.assertContains(product_page, 'Jar / Pouch for this product')
        self.assertContains(product_page, 'Honey 500g Jar with Cap')
        packing_page = self.client.get(reverse('egg_pos_packing'))
        self.assertEqual(packing_page.status_code, 200)
        self.assertContains(packing_page, 'Bulk contents (once per product)')

    def test_label_can_be_shared_across_multiple_products(self):
        for i in range(2):
            self.assertEqual(self.create_honey(f'Honey Shared Label {i}', f'HNY-SHARED-LBL-{i}', self.jar.pk, self.labels[0].pk).status_code, 302)
        self.assertEqual(RetailPackingRecipeLine.objects.filter(material=self.labels[0]).count(), 2)

    def test_label_and_jar_are_validated_separately(self):
        bad_label = self.create_honey('Wrong Label Kind', 'BAD-LABEL', self.jar.pk, self.jar.pk)
        self.assertEqual(bad_label.status_code, 200)
        self.assertFalse(EggPOSProduct.objects.filter(sku='BAD-LABEL').exists())
        bad_jar = self.create_honey('Wrong Jar Kind', 'BAD-JAR', self.labels[0].pk, self.labels[1].pk)
        self.assertEqual(bad_jar.status_code, 200)
        self.assertFalse(EggPOSProduct.objects.filter(sku='BAD-JAR').exists())

    def test_existing_product_can_change_label_without_consuming_stock(self):
        self.create_honey('Honey Change Label', 'HNY-CHG-LBL', self.jar.pk, self.labels[0].pk)
        product = EggPOSProduct.objects.get(sku='HNY-CHG-LBL')
        response = self.client.post(reverse('egg_pos_products'), {
            'action': 'set_packaging', 'product_id': product.pk,
            'container_material_id': self.jar.pk, 'label_material_id': self.labels[1].pk,
        })
        self.assertEqual(response.status_code, 302)
        recipe = RetailPackingRecipe.objects.get(product=product)
        self.assertEqual(recipe.primary_label_material_id, self.labels[1].pk)
        self.assertFalse(recipe.lines.filter(material=self.labels[0]).exists())
        self.assertEqual(recipe.lines.get(material=self.labels[1]).qty_per_unit, Decimal('1'))
        self.assertEqual(recipe.primary_packaging_material_id, self.jar.pk)
        self.assertFalse(self.labels[1].lots.exists())

    def test_previously_recorded_label_can_be_reclassified_safely(self):
        legacy = RetailInputMaterial.objects.create(code='LEGACY-LABEL', name='Old label', kind='packaging', unit='each')
        response = self.client.post(reverse('egg_pos_packing'), {
            'action': 'material_role', 'material_id': legacy.pk, 'packaging_role': 'label',
            'admin_password': 'test-password-123',
        })
        self.assertEqual(response.status_code, 302)
        legacy.refresh_from_db()
        self.assertEqual(legacy.packaging_role, 'label')
        self.create_honey('Honey Locked Jar', 'HNY-LOCKED-JAR', self.jar.pk)
        response = self.client.post(reverse('egg_pos_packing'), {
            'action': 'material_role', 'material_id': self.jar.pk, 'packaging_role': 'label',
            'admin_password': 'test-password-123',
        })
        self.assertEqual(response.status_code, 302)
        self.jar.refresh_from_db()
        self.assertEqual(self.jar.packaging_role, 'container')

    def test_blank_label_keeps_printed_pouch_only(self):
        response = self.create_honey('Preprinted Packed Honey', 'HNY-PRINT-PCH', self.pouch.pk)
        self.assertEqual(response.status_code, 302)
        recipe = RetailPackingRecipe.objects.get(product__sku='HNY-PRINT-PCH')
        self.assertIsNone(recipe.primary_label_material_id)
        self.assertEqual(recipe.lines.count(), 1)

    def test_product_form_exposes_both_separate_fields(self):
        response = self.client.get(reverse('egg_pos_products'))
        self.assertContains(response, 'Jar / Pouch for this product')
        self.assertContains(response, 'Label / Sticker for this product')
        self.assertContains(response, self.labels[0].name)
        self.assertContains(response, self.jar.name)
