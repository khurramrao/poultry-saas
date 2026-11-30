from decimal import Decimal
from django.db import migrations, models

class Migration(migrations.Migration):
    dependencies = [('api', '0108_supplier_payment_material_purchase')]
    operations = [
        migrations.AddField(model_name='eggposcommissionadvancepayment', name='transferred_to_salary', field=models.DecimalField(max_digits=14, decimal_places=2, default=Decimal('0.00'))),
        migrations.AlterField(model_name='eggpossalaryadvance', name='payment_source', field=models.CharField(max_length=10, choices=[('cash','Main Cash'),('bank','Bank / Digital Wallet'),('transfer','Commission advance transfer')])),
    ]
