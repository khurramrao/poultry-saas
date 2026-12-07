from decimal import Decimal
from uuid import uuid4
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from api.models.egg_pos import EggPOSProduct, EggPOSSale
from api.models.egg_pos_prebooking import EggPOSManualPrebooking as Booking
from api.models.retail_packaging import RetailInputMaterial, RetailPackingRecipe
from api.services.egg_pos_prebooking_sale import prefill_for_sale
from api.services.egg_pos_prebooking_whatsapp import build_prebooking_whatsapp

class PrebookingPackagingTests(TestCase):
    def test_mixed_packaging_existing_booking_and_quote(self):
        admin = get_user_model().objects.create_superuser(username='pack-admin', password='test-password')
        self.client.force_login(admin)
        specs = [('Ghee','ghee','jar',2,'2549'),('Egg','egg','tray',2,'1400'),('White Egg','egg','tray',1,'1050'),('Chilli flakes','spices','jar',2,'249'),('Chilli powder','spices','jar',2,'349')]
        data = dict(action='create',request_token=str(uuid4()),customer_name='Test Customer',customer_phone='03001234567',channel='whatsapp')
        for i,(name,category,unit,qty,rate) in enumerate(specs,1):
            product=EggPOSProduct.objects.create(name=name,sku=f'PB-{i}',category=category)
            data.update({f'product_{i}':str(product.pk),f'quantity_{i}':str(qty),f'unit_{i}':unit,f'quoted_unit_price_{i}':rate})
        url=reverse('egg_pos_manual_prebookings')
        self.assertEqual(self.client.post(url,data).status_code,302)
        booking=Booking.objects.get()
        self.assertEqual(booking.total_items_display,'90 eggs · 2 jars · 4 pouches')
        self.assertEqual(booking.total_jars,2)
        self.assertEqual(booking.quoted_items_total,Decimal('10144.00'))
        line=booking.lines.get(product__name='Chilli flakes')
        self.assertEqual((line.unit,line.display_unit,line.quoted_rate_unit,line.quoted_line_total),('jar','Pouches','pouch',Decimal('498.00')))
        response=self.client.get(url)
        self.assertContains(response,'90 eggs · 2 jars · 4 pouches')
        self.assertContains(response,'data-pack-noun="pouch"')
        self.assertContains(response,'Line Total (Rs)')
        message=build_prebooking_whatsapp(booking)['message']
        self.assertIn('▪ *Chilli flakes*\n2 pouches',message)
        self.assertIn('Rs 249 = *Rs 498*',message)
        self.assertIn('90 eggs · 2 jars · 4 pouches',message)
        for amount in ("5,098", "2,800", "1,050", "498", "698"):
            self.assertIn(f"= *Rs {amount}*", message)
        self.assertIn("*Quoted Total: Rs 10,144*", message)
        order_text = message.split("*Order Details:*\n", 1)[1].split("\n\n", 1)[0]
        self.assertEqual(len(order_text.splitlines()), 10)
        self.assertEqual(order_text.count("▪ *"), 5)
        self.assertNotIn("Amount:", order_text)
        self.assertIn("2 pouches × Rs 249 = *Rs 498*", order_text)
        self.assertContains(response, 'class="pb-saved-item"', count=5)
        self.assertContains(response, 'aria-label="Line total">Rs 5,098</strong>')
        self.assertContains(response, 'class="pb-saved-line-total"', count=5)
        self.assertIn("Rs 5,098.00", response.content.decode())
        booking.status='confirmed'; booking.save(update_fields=['status'])
        item=next(x for x in prefill_for_sale(admin,booking.pk,[])['items'] if x['product_id']==line.product_id)
        self.assertEqual((item['unit'],item['eggs'],item['unit_count']),('jar',2,2))
        self.assertEqual(EggPOSSale.objects.count(),0)

    def test_configured_packaging_overrides_category(self):
        product=EggPOSProduct.objects.create(name='Test spice bottle',sku='PB-BOTTLE',category='spices')
        material=RetailInputMaterial.objects.create(code='BOTTLE',name='Glass Bottle',kind='packaging',unit='each')
        RetailPackingRecipe.objects.create(product=product,primary_packaging_material=material)
        booking=Booking.objects.create(customer_name='Test Customer',customer_phone='03001234567',channel='phone')
        booking.lines.create(product=product,quantity=2,unit='jar',quoted_unit_price=Decimal('50'))
        self.assertEqual(booking.total_items_display,'2 bottles')
        self.assertEqual(booking.lines.get().quoted_rate_unit,'bottle')
