from django.test import TestCase
from api.models.egg_pos import EggPOSProduct
from api.models.online_shop import OnlineOffer, OnlineOrderItem
from api.models.retail_packaging import RetailInputMaterial, RetailPackingRecipe


class OnlinePackagingLabelTests(TestCase):
    def test_linked_pouch_and_unchanged_stock_unit(self):
        product = EggPOSProduct.objects.create(name='Chilli flakes', sku='TEST-FLAKES', category='spices', weight_grams=150)
        material = RetailInputMaterial.objects.create(code='TEST-POUCH', name='Black aluminium pouch', kind='packaging', unit='each')
        RetailPackingRecipe.objects.create(product=product, primary_packaging_material=material)
        product.refresh_from_db()
        self.assertEqual(product.stock_unit, 'jar')
        self.assertEqual(product.retail_quantity_label(2), '2 pouches')
        self.assertEqual(OnlineOffer(product=product, pack_size=1).pack_label, '1 pouch')
        self.assertEqual(OnlineOrderItem(product=product, pack_size=1).pack_label, '1 pouch')

    def test_linked_container_overrides_category(self):
        product = EggPOSProduct.objects.create(name='Butter', sku='TEST-BUTTER', category='butter')
        material = RetailInputMaterial.objects.create(code='TEST-JAR', name='Glass jar', kind='packaging', unit='each')
        RetailPackingRecipe.objects.create(product=product, primary_packaging_material=material)
        product.refresh_from_db()
        self.assertEqual(product.retail_pack_noun, 'jar')

    def test_fallbacks(self):
        for category, noun in [('egg', 'egg'), ('honey', 'jar'), ('ghee', 'jar'), ('oils', 'bottle'), ('flour', 'bag'), ('butter', 'tub'), ('other', 'pack')]:
            product = EggPOSProduct(category=category)
            self.assertEqual(product.retail_pack_noun, noun)
        self.assertEqual(OnlineOffer(product=EggPOSProduct(category='egg'), pack_size=12).pack_label, '12 eggs')
